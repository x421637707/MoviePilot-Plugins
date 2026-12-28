from time import strftime, localtime, time
from typing import List, Tuple, Optional, Dict, Any
from pathlib import Path

from app.sdk.events import Event
from app.sdk.logging import logger
from app.sdk.config import settings
from app.sdk.queries import (
    TransferHistorySnapshot as TransferHistory,
    DownloadHistoryFilter,
    QueryPageRequest,
    QuerySort,
    QuerySortField,
    QuerySortDirection,
    list_download_history,
    get_transfer_history,
)
from app.application.history import get_transfer_history_repository
from app.db.oper.downloadhistory import DownloadHistoryOper
from app.sdk.services import DownloaderHelper, StorageHelper
from app.chain.storage import StorageChain
from app.schemas.types import MediaType, MediaImageType, MessageType, MediaSource
from app.schemas.mediaserver import WebhookEventInfo

from .p115_cleanup import (
    P115Cleaner,
    select_video_suffix,
    valid_container_suffix,
    dir_event_allowed,
    is_video_library_item,
    looks_like_media_file,
)
from .notify_text import aggregate_counts, build_sync_del_notification
from .storage_binding import (
    DeleteOutcome,
    ResolvedStorage,
    ResolvedStorageSet,
    StorageBindingError,
    StorageEnumerationError,
    aggregate_delete_status,
    classify_cleanup_result,
    enumerate_storages,
    normalize_storage_ids,
    resolve_dest_storage_in_set,
    resolve_sync_del_storages,
)
from ...core.config import configer
from ...core.i18n import i18n
from ...core.message import post_message
from ...core.plunins import PluginChian
from ...db_manager.oper import TransferHBOper
from ...helper.mediaserver import EmbyOperate
from ...utils.path import PathUtils, PathRemoveUtils
from ...utils.sentry import sentry_manager
from ...utils.webhook import WebhookUtils


# 媒体文件同名旁挂文件的后缀：同目录下与视频主干相同，但不是可删除的媒体本体
_NON_MEDIA_SIDECAR_EXTENSIONS = frozenset(
    {
        "nfo",
        "srt",
        "ass",
        "ssa",
        "sub",
        "idx",
        "sup",
        "vtt",
        "jpg",
        "jpeg",
        "png",
        "webp",
        "bmp",
        "gif",
        "torrent",
        "txt",
        "log",
        "db",
        "xml",
        "json",
        "url",
        "lnk",
        "ini",
        "sfv",
        "md5",
        "part",
        "tmp",
        "bak",
        "strm",
    }
)

_FALLBACK_MEDIA_EXTENSIONS = frozenset(
    {
        "mp4",
        "mkv",
        "ts",
        "iso",
        "rmvb",
        "avi",
        "mov",
        "mpeg",
        "mpg",
        "wmv",
        "3gp",
        "asf",
        "m4v",
        "flv",
        "m2ts",
        "tp",
        "f4v",
        "mts",
        "vob",
        "webm",
        "ogm",
        "mxf",
    }
)


def _media_extensions() -> Tuple[str, ...]:
    """
    读取当前媒体文件后缀，保持 MoviePilot 配置中的偏好顺序

    :return Tuple: 去掉点号并转小写后的媒体后缀，按配置优先级排列
    """
    return tuple(
        str(ext).lstrip(".").lower() for ext in (settings.RMT_MEDIAEXT or []) if ext
    )


@sentry_manager.capture_all_class_exceptions
class MediaSyncDelHelper:
    """
    媒体文件同步删除

    感谢：
      - https://github.com/thsrite/MoviePilot-Plugins/tree/main/plugins.v2/mediasyncdel
        - LICENSE: https://github.com/thsrite/MoviePilot-Plugins/blob/main/LICENSE
      - https://github.com/DDSRem/MoviePilot-Plugins/tree/main/plugins.v2/samediasyncdel
    """

    def __init__(self) -> None:
        self.downloadhis = DownloadHistoryOper()
        self.transferhis = get_transfer_history_repository()
        self.transferhisb = TransferHBOper()
        self.downloader_helper = DownloaderHelper()
        self.chain = PluginChian()
        self.storagechain = StorageChain()
        self.mediaserver_operate = EmbyOperate(func_name="【同步删除】")

        downloader_services = self.downloader_helper.get_services()
        for downloader_name, downloader_info in downloader_services.items():
            if downloader_info.config.default:
                self.default_downloader = downloader_name

    def download_file_del_sync(self, event: Event):
        """
        下载文件删除事件处理
        """
        src = event.event_data.get("src")
        if not src:
            return
        download_hash = self.downloadhis.get_hash_by_fullpath(src)
        if download_hash:
            records = list_download_history(
                filters=DownloadHistoryFilter(download_hash=download_hash),
                page=QueryPageRequest(
                    count=1,
                    sort=QuerySort(
                        field=QuerySortField.ID, direction=QuerySortDirection.DESC
                    ),
                ),
            )
            download_history = records.items[0] if records.items else None
            self.handle_torrent(
                type=download_history.type, src=src, torrent_hash=download_hash
            )
        else:
            logger.warn(f"【同步删除】未查询到文件 {src} 对应的下载记录")

    def remove_by_path(self, path: str, del_source: bool = False):
        """
        通过路径删除历史记录和源文件

        :param path (str): 删除路径
        :param del_source (bool): 删除源文件
        """
        transfer_history = self.transferhisb.get_transfer_his_by_path_title(path)

        if not transfer_history:
            logger.warn(f"【同步删除】无 {path} 有关的历史记录")
            return [], [], 0, []

        del_torrent_hashs = []
        stop_torrent_hashs = []
        error_cnt = 0
        for transferhis in transfer_history:
            dest_path = transferhis.dest

            if not dest_path:
                logger.warn(
                    f"【同步删除】转移记录 {transferhis.id} 目标路径为空，跳过删除"
                )
                continue

            if not PathUtils.has_prefix(dest_path, path):
                logger.warn(f"【同步删除】{dest_path} 不在 {path} 下，跳过删除")
                continue

            if not self._delete_transfer_history(transferhis.id):
                error_cnt += 1
                continue
            logger.info(f"【同步删除】{transferhis.id} {dest_path} 历史记录已删除")

            if del_source:
                if (
                    transferhis.src
                    and Path(transferhis.src).suffix in settings.RMT_MEDIAEXT
                    and transferhis.src_storage == "local"
                    and transferhis.mode != "move"
                ):
                    if Path(transferhis.src).exists():
                        logger.info(f"【同步删除】源文件 {transferhis.src} 开始删除")
                        Path(transferhis.src).unlink(missing_ok=True)
                        logger.info(f"【同步删除】源文件 {transferhis.src} 已删除")
                        PathRemoveUtils.remove_parent_dir(
                            file_path=Path(transferhis.src),
                            mode=settings.RMT_MEDIAEXT,
                            func_type="【同步删除】",
                        )

                    if transferhis.download_hash:
                        try:
                            # 2、判断种子是否被删除完
                            delete_flag, success_flag, handle_torrent_hashs = (
                                self.handle_torrent(
                                    type=transferhis.type,
                                    src=transferhis.src,
                                    torrent_hash=transferhis.download_hash,
                                )
                            )
                            if not success_flag:
                                error_cnt += 1
                            else:
                                if delete_flag:
                                    del_torrent_hashs += handle_torrent_hashs
                                else:
                                    stop_torrent_hashs += handle_torrent_hashs
                        except Exception as e:
                            logger.error("【同步删除】删除种子失败：%s" % str(e))

        return del_torrent_hashs, stop_torrent_hashs, error_cnt, transfer_history

    def _delete_transfer_history(self, history_id: int) -> bool:
        self.transferhis.delete(history_id)
        if get_transfer_history(history_id) is not None:
            logger.warning(
                f"【同步删除】整理记录 {history_id} 仍由宿主持久任务管理，保留关联文件"
            )
            return False
        return True

    def handle_torrent(self, type: str, src: str, torrent_hash: str):
        """
        判断种子是否局部删除
        局部删除则暂停种子
        全部删除则删除种子

        :param type (str): 类型
        :param src (str): 目录
        :param torrent_hash (str): 种子 hash 值
        """
        download_id = torrent_hash
        download = self.default_downloader
        history_key = f"{download}-{torrent_hash}"
        plugin_id = "TorrentTransfer"
        transfer_history = configer.get_plugin_data(
            key=history_key, plugin_id=plugin_id
        )
        logger.info(f"【同步删除】查询到 {history_key} 转种历史 {transfer_history}")

        handle_torrent_hashs = []
        try:
            # 删除本次种子记录
            self.downloadhis.delete_file_by_fullpath(fullpath=src)

            # 根据种子hash查询所有下载器文件记录
            download_files = self.downloadhis.get_files_by_hash(
                download_hash=torrent_hash
            )
            if not download_files:
                logger.error(
                    f"【同步删除】未查询到种子任务 {torrent_hash} 存在文件记录，未执行下载器文件同步或该种子已被删除"
                )
                return False, False, []

            # 查询未删除数
            no_del_cnt = 0
            for download_file in download_files:
                if (
                    download_file
                    and download_file.state
                    and int(download_file.state) == 1
                ):
                    no_del_cnt += 1

            if no_del_cnt > 0:
                logger.info(
                    f"【同步删除】查询种子任务 {torrent_hash} 存在 {no_del_cnt} 个未删除文件，执行暂停种子操作"
                )
                delete_flag = False
            else:
                logger.info(
                    f"【同步删除】查询种子任务 {torrent_hash} 文件已全部删除，执行删除种子操作"
                )
                delete_flag = True

            # 如果有转种记录，则删除转种后的下载任务
            if transfer_history and isinstance(transfer_history, dict):
                download = transfer_history["to_download"]
                download_id = transfer_history["to_download_id"]
                delete_source = transfer_history["delete_source"]

                # 删除种子
                if delete_flag:
                    # 删除转种记录
                    configer.del_plugin_data(key=history_key, plugin_id=plugin_id)

                    # 转种后未删除源种时，同步删除源种
                    if not delete_source:
                        logger.info(
                            f"【同步删除】{history_key} 转种时未删除源下载任务，开始删除源下载任务…"
                        )

                        # 删除源种子
                        logger.info(
                            f"【同步删除】删除源下载器下载任务：{self.default_downloader} - {torrent_hash}"
                        )
                        self.chain.remove_torrents(torrent_hash)
                        handle_torrent_hashs.append(torrent_hash)

                    # 删除转种后任务
                    logger.info(
                        f"【同步删除】删除转种后下载任务：{download} - {download_id}"
                    )
                    # 删除转种后下载任务
                    self.chain.remove_torrents(hashs=torrent_hash, downloader=download)
                    handle_torrent_hashs.append(download_id)
                else:
                    # 暂停种子
                    # 转种后未删除源种时，同步暂停源种
                    if not delete_source:
                        logger.info(
                            f"【同步删除】{history_key} 转种时未删除源下载任务，开始暂停源下载任务…"
                        )

                        # 暂停源种子
                        logger.info(
                            f"【同步删除】暂停源下载器下载任务：{self.default_downloader} - {torrent_hash}"
                        )
                        self.chain.stop_torrents(torrent_hash)
                        handle_torrent_hashs.append(torrent_hash)

                    logger.info(
                        f"【同步删除】暂停转种后下载任务：{download} - {download_id}"
                    )
                    # 删除转种后下载任务
                    self.chain.stop_torrents(hashs=download_id, downloader=download)
                    handle_torrent_hashs.append(download_id)
            else:
                # 未转种的情况
                if delete_flag:
                    # 删除源种子
                    logger.info(
                        f"【同步删除】删除源下载器下载任务：{download} - {download_id}"
                    )
                    self.chain.remove_torrents(download_id)
                else:
                    # 暂停源种子
                    logger.info(
                        f"【同步删除】暂停源下载器下载任务：{download} - {download_id}"
                    )
                    self.chain.stop_torrents(download_id)
                handle_torrent_hashs.append(download_id)

            # 处理辅种
            handle_torrent_hashs = self.__del_seed(
                download_id=download_id,
                delete_flag=delete_flag,
                handle_torrent_hashs=handle_torrent_hashs,
            )
            # 处理合集
            if str(type) == "电视剧":
                handle_torrent_hashs = self.__del_collection(
                    src=src,
                    delete_flag=delete_flag,
                    torrent_hash=torrent_hash,
                    download_files=download_files,
                    handle_torrent_hashs=handle_torrent_hashs,
                )
            return delete_flag, True, handle_torrent_hashs
        except Exception as e:
            logger.error(f"【同步删除】删种失败： {str(e)}")
            return False, False, []

    def __del_collection(
        self,
        src: str,
        delete_flag: bool,
        torrent_hash: str,
        download_files: list,
        handle_torrent_hashs: list,
    ):
        """
        处理做种合集

        :param src (str): 路径
        :param delete_flag (bool): 删除合集种子
        :param torrent_hash (str): 种子 hash 值
        :param download_files (list): 下载文件列表
        :param handle_torrent_hashs (list): 种子文件 hash 列表
        """
        try:
            src_download_files = self.downloadhis.get_files_by_fullpath(fullpath=src)
            if src_download_files:
                for download_file in src_download_files:
                    # src查询记录 判断download_hash是否不一致
                    if (
                        download_file
                        and download_file.download_hash
                        and str(download_file.download_hash) != str(torrent_hash)
                    ):
                        # 查询新download_hash对应files数量
                        hash_download_files = self.downloadhis.get_files_by_hash(
                            download_hash=download_file.download_hash
                        )
                        # 新download_hash对应files数量 > 删种download_hash对应files数量 = 合集种子
                        if (
                            hash_download_files
                            and len(hash_download_files) > len(download_files)
                            and hash_download_files[0].id > download_files[-1].id
                        ):
                            # 查询未删除数
                            no_del_cnt = 0
                            for hash_download_file in hash_download_files:
                                if (
                                    hash_download_file
                                    and hash_download_file.state
                                    and int(hash_download_file.state) == 1
                                ):
                                    no_del_cnt += 1
                            if no_del_cnt > 0:
                                logger.info(
                                    f"【同步删除】合集种子 {download_file.download_hash} 文件未完全删除，执行暂停种子操作"
                                )
                                delete_flag = False

                            # 删除合集种子
                            if delete_flag:
                                self.chain.remove_torrents(
                                    hashs=download_file.download_hash,
                                    downloader=download_file.downloader,
                                )
                                logger.info(
                                    f"【同步删除】删除合集种子 {download_file.downloader} {download_file.download_hash}"
                                )
                            else:
                                # 暂停合集种子
                                self.chain.stop_torrents(
                                    hashs=download_file.download_hash,
                                    downloader=download_file.downloader,
                                )
                                logger.info(
                                    f"【同步删除】暂停合集种子 {download_file.downloader} {download_file.download_hash}"
                                )
                            # 已处理种子+1
                            handle_torrent_hashs.append(download_file.download_hash)

                            # 处理合集辅种
                            handle_torrent_hashs = self.__del_seed(
                                download_id=download_file.download_hash,
                                delete_flag=delete_flag,
                                handle_torrent_hashs=handle_torrent_hashs,
                            )
        except Exception as e:
            logger.error(f"【同步删除】处理 {torrent_hash} 合集失败: {e}")

        return handle_torrent_hashs

    def __del_seed(self, download_id, delete_flag, handle_torrent_hashs):
        """
        删除辅种

        :param download_id (str): 下载 ID
        :param delete_flag (bool): 删除辅种
        :param handle_torrent_hashs (list): 种子 hash 列表
        """
        # 查询是否有辅种记录
        history_key = download_id
        plugin_id = "IYUUAutoSeed"
        seed_history = (
            configer.get_plugin_data(key=history_key, plugin_id=plugin_id) or []
        )
        logger.info(f"【同步删除】查询到 {history_key} 辅种历史 {seed_history}")

        # 有辅种记录则处理辅种
        if seed_history and isinstance(seed_history, list):
            for history in seed_history:
                downloader = history.get("downloader")
                torrents = history.get("torrents")
                if not downloader or not torrents:
                    return
                if not isinstance(torrents, list):
                    torrents = [torrents]

                # 删除辅种历史
                for torrent in torrents:
                    handle_torrent_hashs.append(torrent)
                    # 删除辅种
                    if delete_flag:
                        logger.info(f"【同步删除】删除辅种：{downloader} - {torrent}")
                        self.chain.remove_torrents(hashs=torrent, downloader=downloader)
                    # 暂停辅种
                    else:
                        self.chain.stop_torrents(hashs=torrent, downloader=downloader)
                        logger.info(f"【同步删除】辅种：{downloader} - {torrent} 暂停")

                    # 处理辅种的辅种
                    handle_torrent_hashs = self.__del_seed(
                        download_id=torrent,
                        delete_flag=delete_flag,
                        handle_torrent_hashs=handle_torrent_hashs,
                    )

            # 删除辅种历史
            if delete_flag:
                configer.del_plugin_data(key=history_key, plugin_id=plugin_id)
        return handle_torrent_hashs

    def __get_p115_media_suffix(
        self,
        file_path: str,
        p115_library_path: str,
        storage: Optional[str] = None,
    ) -> Optional[str]:
        """
        115 网盘 遍历文件夹获取媒体文件后缀

        :param file_path (str): 文件路径
        :param p115_library_path (str): 115 网盘 媒体库路径映射
        :param storage (str): 解析后的存储引用（绑定实例 ID 或类型别名），
            空时回退 storage_module 类型别名（旧行为）
        """
        stem_suffix = Path(Path(file_path).stem).suffix
        mediaext = {ext.lstrip(".").lower() for ext in settings.RMT_MEDIAEXT or []}
        if stem_suffix and stem_suffix.lstrip(".").lower() in mediaext:
            return stem_suffix.lstrip(".")

        _, sub_paths = PathUtils.get_p115_media_path(file_path, p115_library_path)
        if not sub_paths:
            return None
        file_path = file_path.replace(sub_paths[0], sub_paths[2]).replace("\\", "/")
        file_dir = Path(file_path).parent
        file_basename = Path(file_path).stem
        try:
            file_dir_fileitem = self.storagechain.get_file_item(
                storage=storage or configer.storage_module, path=Path(file_dir)
            )
            if not file_dir_fileitem:
                return None
            return select_video_suffix(
                self.storagechain.list_files(file_dir_fileitem),
                file_basename,
                settings.RMT_MEDIAEXT or _FALLBACK_MEDIA_EXTENSIONS,
                settings.RMT_SUBEXT or [],
                settings.RMT_AUDIOEXT or [],
            )
        except Exception as e:
            logger.error(f"【同步删除】获取115网盘媒体后缀失败: {e}")
        return None

    @staticmethod
    def __get_remove_type(
        media_type: str,
        season_num: Optional[str],
        episode_num: Optional[str],
    ) -> Optional[str]:
        """
        获取删除媒体的类型

        :param media_type (str): 媒体类型
        :param season_num (str): 季数
        :param episode_num (str): 集数
        """
        # 季数
        if season_num and str(season_num).isdigit():
            season_num = str(season_num).rjust(2, "0")
        else:
            season_num = None
        # 集数
        if episode_num and str(episode_num).isdigit():
            episode_num = str(episode_num).rjust(2, "0")
        else:
            episode_num = None
        # 类型
        mtype = MediaType.MOVIE if media_type in ["Movie", "MOV"] else MediaType.TV

        # 删除电影
        if mtype == MediaType.MOVIE:
            msg = "movie"
        # 删除电视剧
        elif mtype == MediaType.TV and not season_num and not episode_num:
            msg = "tv"
        # 删除季
        elif mtype == MediaType.TV and season_num and not episode_num:
            msg = "tv_season"
        # 删除集
        elif mtype == MediaType.TV and season_num and episode_num:
            msg = "tv_episode"
        else:
            return None
        return msg

    def __get_transfer_his(
        self,
        media_type: str,
        media_name: str,
        media_path: str,
        tmdb_id: int,
        season_num: Optional[str],
        episode_num: Optional[str],
    ) -> Tuple[str, List[TransferHistory]]:
        """
        查询转移记录

        :param media_type (str): 媒体类型
        :param media_name (str): 媒体名称
        :param media_path (str): 媒体路径
        :param tmdb_id (int): TMDB ID
        :param season_num (str): 季数
        :param episode_num (str): 集数
        """
        if not tmdb_id or not str(tmdb_id).isdigit() or int(tmdb_id) <= 0:
            logger.warning("【同步删除】缺少有效 TMDB 身份，拒绝扩大历史查询范围")
            return "", []
        # 季数
        if season_num and str(season_num).isdigit():
            season_num = str(season_num).rjust(2, "0")
        else:
            season_num = None
        # 集数
        if episode_num and str(episode_num).isdigit():
            episode_num = str(episode_num).rjust(2, "0")
        else:
            episode_num = None

        # 类型
        mtype = MediaType.MOVIE if media_type in ["Movie", "MOV"] else MediaType.TV
        # 删除多版本电影
        if mtype == MediaType.MOVIE and configer.sync_del_remove_versions:
            msg, transfer_history = "", []
            transfer_his = self.transferhisb.get_by_dest(media_path)
            if transfer_his:
                msg, transfer_history = (
                    f"电影 {media_name} {tmdb_id}",
                    [transfer_his],
                )
        # 删除电影
        elif mtype == MediaType.MOVIE:
            msg = f"电影 {media_name} {tmdb_id}"
            transfer_history: List[TransferHistory] = (
                self.transferhisb.list_by_media_identity(
                    media_source=MediaSource.TMDB,
                    media_id=str(tmdb_id),
                    media_type=mtype,
                    dest=media_path,
                )
            )
        # 删除电视剧
        elif mtype == MediaType.TV and not season_num and not episode_num:
            msg = f"剧集 {media_name} {tmdb_id}"
            transfer_history: List[TransferHistory] = (
                self.transferhisb.list_by_media_identity(
                    media_source=MediaSource.TMDB,
                    media_id=str(tmdb_id),
                    media_type=mtype,
                )
            )
        # 季处理为集（多版本季删除）
        elif (
            mtype == MediaType.TV
            and season_num
            and not episode_num
            and configer.sync_del_remove_versions
        ):
            msg, transfer_history = "", []
            transfer_his = self.transferhisb.get_by_dest(media_path)
            if transfer_his:
                msg, transfer_history = (
                    f"剧集 {media_name} S{season_num}{transfer_his.episodes} {tmdb_id}",
                    [transfer_his],
                )
        # 删除季
        elif mtype == MediaType.TV and season_num and not episode_num:
            if not season_num or not str(season_num).isdigit():
                logger.error(f"【同步删除】{media_name} 季同步删除失败，未获取到具体季")
                return "", []
            msg = f"剧集 {media_name} S{season_num} {tmdb_id}"
            transfer_history: List[TransferHistory] = (
                self.transferhisb.list_by_media_identity(
                    media_source=MediaSource.TMDB,
                    media_id=str(tmdb_id),
                    media_type=mtype,
                    season=f"S{season_num}",
                )
            )
        # 删除集
        elif mtype == MediaType.TV and season_num and episode_num:
            if (
                not season_num
                or not str(season_num).isdigit()
                or not episode_num
                or not str(episode_num).isdigit()
            ):
                logger.error(f"【同步删除】{media_name} 集同步删除失败，未获取到具体集")
                return "", []
            msg = f"剧集 {media_name} S{season_num}E{episode_num} {tmdb_id}"
            transfer_history: List[TransferHistory] = (
                self.transferhisb.list_by_media_identity(
                    media_source=MediaSource.TMDB,
                    media_id=str(tmdb_id),
                    media_type=mtype,
                    season=f"S{season_num}",
                    episode=f"E{episode_num}",
                    dest=media_path,
                )
            )
        else:
            return "", []
        return msg, transfer_history

    @staticmethod
    def __resolve_media_extension(item: Any) -> str:
        """
        提取文件项的媒体后缀

        优先使用 FileItem.extension，缺失时回退解析路径后缀，
        避免不同储存实现字段填充不一致导致判定失效

        :param item (Any): 文件项

        :return str: 去掉点号的小写后缀，无法判定时返回空字符串
        """
        extension = str(getattr(item, "extension", None) or "").strip().lstrip(".")
        if extension:
            return extension.lower()
        return Path(str(getattr(item, "path", "") or "")).suffix.lstrip(".").lower()

    def __match_stem_candidates(
        self, parent_item: Any, stem: str, preferred_extension: str = ""
    ) -> List[Any]:
        """
        在父目录中收集与给定主干同名、且确属媒体文件的条目

        典型媒体目录中 `Movie (2020).mkv` 与 `Movie (2020).nfo`、`.srt`、`.jpg`
        的主干完全相同，因此必须按媒体后缀排除旁挂文件，
        否则后续删除会命中字幕、元数据或封面，而真正的视频仍留在网盘。

        排序保证结果确定：同名后缀优先，其次按 RMT_MEDIAEXT 的偏好顺序，
        最后按路径字典序；删除调用在无法唯一确认时拒绝扩大删除范围。

        :param parent_item (Any): 父目录文件项
        :param stem (str): 文件名主干
        :param preferred_extension (str): 期望的后缀，用于同主干多候选时的优先选择

        :return List: 按优先级排序的候选文件项
        """
        media_extensions = _media_extensions()
        preferred = preferred_extension.lstrip(".").lower()
        ranked: List[Tuple[Tuple[int, int, str], Any]] = []
        for item in self.storagechain.list_files(parent_item) or []:
            if item.type != "file" or item.basename != stem:
                continue
            extension = self.__resolve_media_extension(item)
            if media_extensions:
                if extension not in media_extensions:
                    logger.debug(
                        f"【同步删除】跳过同名非媒体文件：{item.path}（后缀 {extension or '未知'}）"
                    )
                    continue
                order = media_extensions.index(extension)
            else:
                if (
                    not extension
                    or extension in _NON_MEDIA_SIDECAR_EXTENSIONS
                    or extension not in _FALLBACK_MEDIA_EXTENSIONS
                ):
                    logger.debug(
                        f"【同步删除】跳过同名非媒体文件：{item.path}（后缀 {extension or '未知'}）"
                    )
                    continue
                order = 0
            same_extension = 0 if preferred and extension == preferred else 1
            ranked.append(
                ((same_extension, order, str(getattr(item, "path", "") or "")), item)
            )
        ranked.sort(key=lambda entry: entry[0])
        return [item for _, item in ranked]

    def __match_file_by_stem(self, storage: str, file_path: str):
        """
        按文件名主干在父目录中查找网盘真实媒体文件

        用于 Emby 上报的容器格式与网盘扩展名不一致的场景，
        例如 115 上的 (48).mov 被 Emby 识别为 mp4。

        :param storage (str): 储存类型
        :param file_path (str): 按 Emby 容器格式拼出的期望路径

        :return FileItem: 匹配到的文件项，未找到返回 None
        """
        try:
            path = Path(file_path)
            parent_item = self.storagechain.get_file_item(
                storage=storage, path=path.parent
            )
            if not parent_item:
                return None
            candidates = self.__match_stem_candidates(
                parent_item, path.stem, path.suffix
            )
            if not candidates:
                return None
            if len(candidates) > 1:
                candidate_count = len(candidates)
                preferred = path.suffix.lstrip(".").lower()
                preferred_candidates = [
                    candidate
                    for candidate in candidates
                    if self.__resolve_media_extension(candidate) == preferred
                ]
                if len(preferred_candidates) != 1:
                    logger.warning(
                        f"【同步删除】同主干存在多个媒体文件，无法安全确定删除目标：{file_path}"
                    )
                    return None
                candidates = preferred_candidates
                logger.info(
                    f"【同步删除】同名同主干媒体文件 {candidate_count} 个，"
                    f"按上报后缀选择：{candidates[0].path}"
                )
            logger.info(
                f"【同步删除】按文件名主干匹配到网盘真实文件：{candidates[0].path}"
            )
            return candidates[0]
        except Exception as e:
            logger.warn(f"【同步删除】按文件名主干匹配网盘文件失败：{e}")
        return None

    def __make_p115_cleaner(
        self,
        storage_ref: Optional[str] = None,
        storage_type: Optional[str] = None,
    ) -> P115Cleaner:
        """
        构造清理器；绑定实例 ID 时把 ID 与类型一并加入目录清理白名单，
        否则传 ID 时根路径校验会被跳过、空目录清理失效
        """
        dir_cleanup_storages = {"u115", "115网盘Plus", "CloudDrive储存"}
        if storage_ref:
            dir_cleanup_storages.add(storage_ref)
        if storage_type:
            dir_cleanup_storages.add(storage_type)
        return P115Cleaner(
            self.storagechain,
            video_exts=settings.RMT_MEDIAEXT or _FALLBACK_MEDIA_EXTENSIONS,
            sub_exts=settings.RMT_SUBEXT or [],
            audio_exts=settings.RMT_AUDIOEXT or [],
            dir_cleanup_storages=dir_cleanup_storages,
        )

    def __resolve_sync_del_storages(
        self,
        sync_del_storage_id: Optional[str],
        sync_del_storage_ids: Optional[List[str]] = None,
    ) -> ResolvedStorageSet:
        """
        解析同步删除主绑定 + 白名单放行集合；绑定时枚举宿主命名存储
        精确匹配，任一失效整体抛错 fail-closed

        :param sync_del_storage_id (str): 主绑定实例 ID，空=旧行为
        :param sync_del_storage_ids (list): 白名单放行实例 ID 列表
        """
        storages = None
        if (sync_del_storage_id and str(sync_del_storage_id).strip()) or (
            normalize_storage_ids(sync_del_storage_ids)
        ):
            # 宿主枚举间歇返回空：短重试+成功结果兜底；枚举彻底失败
            # 传 None 让 resolve 报「无法枚举」而非误判绑定不存在，
            # 两种情况都 fail-closed 拒绝删除。
            try:
                storages = (
                    enumerate_storages(
                        StorageHelper().get_storagies,
                        log=lambda msg: logger.warning(f"【同步删除】{msg}"),
                    )
                    or None
                )
            except StorageEnumerationError as e:
                logger.warning(f"【同步删除】{e}")
                storages = None
        return resolve_sync_del_storages(
            sync_del_storage_id,
            sync_del_storage_ids,
            configer.storage_module,
            storages,
        )

    def __delete_p115_files(
        self,
        storage: str,
        file_path: str,
        media_name: str,
        library_root: Optional[str] = None,
        allow_dir: bool = False,
        storage_type: Optional[str] = None,
        storage_name: Optional[str] = None,
    ) -> DeleteOutcome:
        """
        删除 115 网盘视频及其外挂字幕；子树内已无视频/strm 时清理已识别的刮削文件，
        并在目录变空后逐级向上删除空目录（止于媒体库根，根本身不删）。Season/Series
        目录事件（allow_dir）在双扫描确认后对目录发起一次递归删除并复核（避免逐文件
        数千次调用触发风控）；路径映射第三段必须是 Emby 媒体库根目录（一库一映射）。
        115 没有原子快照/锁，扫描到删除之间新写入的文件无法完全排除。

        前置检查（目标类型、目录可列出、字幕归属）全部通过后才开始写入。

        :param storage (str): 存储引用（绑定实例 ID 或旧类型别名）
        :param file_path (str): 视频文件的 115 路径（精确路径）
        :param media_name (str): 媒体名称
        :param library_root (str): 115 媒体库根，空目录清理止于此（不含）
        :param allow_dir (bool): 是否为明确的季或剧集目录事件
        :param storage_type (str): 提供方类型，空时按 storage 本身判断（旧别名调用）
        :param storage_name (str): 存储显示名，日志用

        :return DeleteOutcome: 三态结果，bool 值与 ok 一致（兼容旧调用方）
        """
        effective_type = storage_type or storage
        display_name = storage_name or storage
        try:
            if effective_type not in {"u115", "115网盘Plus", "CloudDrive储存"}:
                raise OSError(f"不支持的储存类型: {effective_type}")
            res = self.__make_p115_cleaner(storage, effective_type).delete_group(
                storage, file_path, library_root, allow_dir
            )

        except Exception as e:
            logger.error(f"【同步删除】{media_name} 删除网盘媒体 {file_path} 失败: {e}")
            return DeleteOutcome(False, "failed")
        outcome = classify_cleanup_result(res)
        logger.info(
            f"【同步删除】{media_name} 存储复核: 存储={display_name}({storage}) "
            f"类型={effective_type} 目标={file_path} "
            f"目标存在={res.target_present} 父目录存在={res.parent_present} "
            f"不存在范围={res.absent_scope or '无'} 判定={outcome.status}"
        )
        if res.ok:
            logger.info(
                f"【同步删除】{media_name} 网盘清理已复核({res.mode}): "
                f"{'目标已不存在' if res.video_already_absent else '已删除'} "
                f"文件删除数={len(res.files_deleted)} 残留文件清理数={len(res.leftovers_deleted)} "
                f"字幕删除={res.subtitles_deleted} 字幕保留={res.subtitles_kept} "
                f"目录删除={res.dirs_deleted} 目录停止={res.dir_stop_reason}"
            )
            if outcome.status == "unverified_absent":
                logger.warning(
                    f"【同步删除】{media_name} 目标与父目录均不存在，删除数=0，"
                    f"未能确认源文件已删除（存储={display_name} 目标={file_path}），"
                    "请检查存储绑定或是否已被手动删除"
                )
        else:
            logger.error(
                f"【同步删除】{media_name} 网盘清理未完成 {file_path}: "
                f"{res.reason or ''} {res.errors} 已删字幕={res.subtitles_deleted} "
                f"已删目录={res.dirs_deleted}"
            )
        return outcome

    def __cleanup_dir_leftovers(
        self,
        storage: str,
        storage_type: Optional[str],
        storage_name: Optional[str],
        media_name: str,
        media_path: str,
        library_root: Optional[str],
    ) -> Optional[DeleteOutcome]:
        """
        目录级同步删除的残留兜底清理

        整理记录只覆盖部分集数（记录被数据清理裁掉、手动上传等）时，按记录逐条
        删完后目录里仍会留下视频。此处只读扫描该目录，确认没有残留视频则直接返回；
        扫描通过（路径在媒体库根之下、树内只有视频与刮削/字幕文件）才执行目录级
        递归删除并复核，未知文件等异常情形只告警跳过，交给人工处理。

        :param storage (str): 存储引用（绑定实例 ID 或旧类型别名）
        :param storage_type (str): 提供方类型，空时按 storage 本身判断
        :param storage_name (str): 存储显示名，日志用
        :param media_name (str): 媒体名称
        :param media_path (str): 115 网盘目录路径
        :param library_root (str): 115 媒体库根，空目录清理止于此（不含）

        :return Optional[DeleteOutcome]: 目录清理结果；无残留或拒绝清理时返回 None
        """
        effective_type = storage_type or storage
        display_name = storage_name or storage
        try:
            cleaner = self.__make_p115_cleaner(storage, effective_type)
            plan = cleaner.plan_dir(storage, media_path, library_root)
        except Exception as e:
            logger.error(
                f"【同步删除】{media_name} 目录残留扫描 {media_path} 失败: {e}"
            )
            return None
        if plan.absent_scope == "dir":
            logger.info(f"【同步删除】{media_name} 目录 {media_path} 已不存在，无残留")
            return None
        if not plan.ok:
            if plan.present and plan.videos == 0:
                logger.info(
                    f"【同步删除】{media_name} 目录 {media_path} 已无视频残留，跳过兜底清理"
                )
            else:
                logger.warning(
                    f"【同步删除】{media_name} 目录残留清理跳过 {media_path}: {plan.reason}"
                )
            return None
        logger.warning(
            f"【同步删除】{media_name} 整理记录仅覆盖部分集数，"
            f"目录 {media_path} 仍有 {plan.videos} 个视频，执行目录级兜底清理"
        )
        try:
            res = cleaner.execute_dir(storage, plan)
        except Exception as e:
            logger.error(
                f"【同步删除】{media_name} 目录残留清理 {media_path} 失败: {e}"
            )
            return DeleteOutcome(False, "failed")
        outcome = classify_cleanup_result(res)
        logger.info(
            f"【同步删除】{media_name} 存储复核: 存储={display_name}({storage}) "
            f"类型={effective_type} 目标={media_path} "
            f"目标存在={res.target_present} 父目录存在={res.parent_present} "
            f"不存在范围={res.absent_scope or '无'} 判定={outcome.status}"
        )
        if res.ok:
            logger.info(
                f"【同步删除】{media_name} 网盘清理已复核({res.mode}): "
                f"{'目标已不存在' if res.video_already_absent else '已删除'} "
                f"文件删除数={len(res.files_deleted)} 残留文件清理数={len(res.leftovers_deleted)} "
                f"字幕删除={res.subtitles_deleted} 字幕保留={res.subtitles_kept} "
                f"目录删除={res.dirs_deleted} 目录停止={res.dir_stop_reason}"
            )
        else:
            logger.error(
                f"【同步删除】{media_name} 目录残留清理未完成 {media_path}: "
                f"{res.reason or ''} {res.errors} 已删目录={res.dirs_deleted}"
            )
        return outcome

    def sync_del_by_webhook(
        self,
        event_data: WebhookEventInfo,
        enabled: bool,
        notify: bool,
        del_source: bool,
        p115_library_path: Optional[str],
        p115_force_delete_files: bool,
        sync_del_storage_id: Optional[str] = None,
        sync_del_storage_ids: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        通过Webhook事件同步删除媒体

        :param event_data (WebhookEventInfo): 事件数据
        :param enabled (bool): 是否启用
        :param notify (bool): 是否通知
        :param del_source (bool): 是否删除源文件
        :param p115_library_path (str): 115 网盘媒体库路径映射
        :param p115_force_delete_files (bool): 115 网盘强制删除
        :param sync_del_storage_id (str): 主绑定命名存储实例 ID（入队快照），
            空=旧行为按 storage_module 类型取首个配置
        :param sync_del_storage_ids (list): 白名单放行实例 ID（入队快照）
        """
        if not enabled:
            return None

        event_type = event_data.event

        # 神医助手深度删除标识
        if not event_type or str(event_type) != "deep.delete":
            return None

        logger.debug(f"【同步删除】收到删除事件: {event_data}")

        # 媒体类型
        media_type = event_data.item_type
        # 媒体名称
        media_name = event_data.item_name
        # 媒体路径
        media_path = event_data.item_path
        # tmdb_id
        tmdb_id = event_data.tmdb_id
        # 季数
        season_num = event_data.season_id
        # 集数
        episode_num = event_data.episode_id
        # 原始数据
        json_object = getattr(event_data, "json_object", {})

        # 仅限视频库：音乐/照片/图书/合集等条目不做同步删除
        json_object = json_object if isinstance(json_object, dict) else {}
        item = json_object.get("Item")
        item = item if isinstance(item, dict) else {}
        json_object = {**json_object, "Item": item}
        _raw_type = item.get("Type")
        if _raw_type is None:
            # MOV/TV 是宿主归一化类型，不能证明原条目属于视频库
            _raw_type = media_type if is_video_library_item(media_type) else None
        if not is_video_library_item(_raw_type):
            logger.warn(
                f"【同步删除】{media_name} 条目类型 {_raw_type} 不属于视频库，跳过"
            )
            return None

        # 对于 Emby 新版本 API 单独处理，兼容季删除
        if json_object.get("Item", {}).get("Type", None) == "Season":
            if not season_num and episode_num:
                season_num = episode_num
                episode_num = None

        remove_type = self.__get_remove_type(media_type, season_num, episode_num)
        if remove_type in ["tv_season", "movie"] and configer.sync_del_remove_versions:
            # 为了支持多版本删除，电影和季删除统一退回为集删除
            description = json_object.get("Description", "")
            item_paths = WebhookUtils.parse_item_paths_from_description(description)

            if not item_paths:
                original_path = event_data.item_path
                if original_path:
                    item_paths = [original_path]
                else:
                    logger.warn(
                        f"【同步删除】{media_name} 同步删除失败，未找到Item Path"
                    )
                    return None

            logger.info(
                f"【同步删除】{media_name} 从Description解析到 {len(item_paths)} 个Item Path: {item_paths}"
            )
        else:
            if not media_path:
                logger.warn(f"【同步删除】{media_name} 同步删除失败，未找到Item Path")
                return None
            item_paths = [media_path]

        if not p115_library_path:
            return None

        # 入口解析一次绑定存储，整条链透传，避免同一任务内多次解析不一致；
        # 绑定失效是硬错误：拒绝删除并通知，绝不回落同类型首个账号
        try:
            resolved_storages = self.__resolve_sync_del_storages(
                sync_del_storage_id, sync_del_storage_ids
            )
        except Exception as e:
            logger.error(f"【同步删除】{media_name} 存储绑定解析失败，拒绝删除: {e}")
            if notify:
                post_message(
                    mtype=MessageType.Plugin,
                    title=i18n.translate("media_sync_del_storage_error_title"),
                    text=(
                        f"{media_name}\n"
                        f"{i18n.translate('sync_del_storage_binding_error', error=str(e))}\n"
                        f"时间 {strftime('%Y-%m-%d %H:%M:%S', localtime(time()))}"
                    ),
                )
            return {
                "msg": media_name,
                "error_cnt": 1,
                "warning_cnt": 0,
                "status": "failed",
                "storage_id": sync_del_storage_id,
                "storage_name": None,
                "media_name": media_name,
            }

        results = []
        for media_path in item_paths:
            if not media_path:
                continue

            media_suffix = None

            status, _ = PathUtils.get_p115_media_path(media_path, p115_library_path)
            if not status:
                logger.warn(
                    f"【同步删除】{media_name} 路径 {media_path} 同步删除失败，未识别到115网盘储存类型，跳过"
                )
                continue

            # 对于 115 网盘文件需要获取媒体后缀名
            _is_folder = bool(json_object.get("Item", {}).get("IsFolder"))
            if Path(media_path).suffix and (
                not _is_folder
                or looks_like_media_file(media_path, settings.RMT_MEDIAEXT or [])
            ):
                media_suffix = valid_container_suffix(
                    json_object.get("Item", {}).get("Container", None),
                    settings.RMT_MEDIAEXT or [],
                    settings.RMT_SUBEXT or [],
                    settings.RMT_AUDIOEXT or [],
                )
                if not media_suffix:
                    media_suffix = self.__get_p115_media_suffix(
                        media_path, p115_library_path, resolved_storages.primary.ref
                    )
                    if not media_suffix:
                        logger.warn(
                            f"【同步删除】{media_name} 路径 {media_path} 同步删除失败，未识别媒体后缀名，跳过"
                        )
                        continue
            else:
                logger.debug(
                    f"【同步删除】{media_name} 路径 {media_path} 跳过识别媒体后缀名"
                )

            # 单集或单季缺失 TMDB ID 获取
            current_tmdb_id = tmdb_id
            if (episode_num or season_num) and (
                not current_tmdb_id or not str(current_tmdb_id).isdigit()
            ):
                series_id = json_object.get("Item", {}).get("SeriesId")
                if series_id and configer.sync_del_mediaservers:
                    series_tmdb_id = self.mediaserver_operate.get_series_tmdb_id(
                        configer.sync_del_mediaservers[0], series_id
                    )
                    if series_tmdb_id:
                        current_tmdb_id = series_tmdb_id

            tmdb_id_int: Optional[int] = None
            if current_tmdb_id and str(current_tmdb_id).isdigit():
                tmdb_id_int = int(current_tmdb_id)

            if not tmdb_id_int:
                if not p115_force_delete_files:
                    logger.warn(
                        f"【同步删除】{media_name} 路径 {media_path} 同步删除失败，未获取到TMDB ID，请检查媒体库媒体是否刮削，跳过"
                    )
                    continue

            result = self.__sync_del(
                media_type=media_type,
                media_name=media_name,
                media_path=media_path,
                tmdb_id=tmdb_id_int,
                season_num=season_num,
                episode_num=episode_num,
                media_suffix=media_suffix,
                p115_library_path=p115_library_path,
                p115_force_delete_files=p115_force_delete_files,
                del_source=del_source,
                notify=notify,
                allow_dir=dir_event_allowed(
                    json_object.get("Item", {}).get("Type"),
                    json_object.get("Item", {}).get("IsFolder"),
                ),
                resolved_storage=resolved_storages,
            )
            if result:
                results.append(result)

        return results[-1] if results else None

    def __sync_del(
        self,
        media_type: str,
        media_name: str,
        media_path: str,
        tmdb_id: int,
        season_num: Optional[str],
        episode_num: Optional[str],
        media_suffix: Optional[str],
        p115_library_path: Optional[str],
        p115_force_delete_files: bool,
        del_source: bool,
        notify: bool,
        allow_dir: bool = False,
        resolved_storage: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        执行同步删除

        :param media_type (str): 媒体类型
        :param media_name (str): 媒体名称
        :param media_path (str): 媒体路径
        :param tmdb_id (int): TMDB ID
        :param season_num (str): 季数
        :param episode_num (str): 集数
        :param media_suffix (str): 媒体后缀
        :param p115_library_path (str): 115 网盘 媒体库路径映射
        :param p115_force_delete_files (bool): 115 网盘 强制删除
        :param del_source (bool): 是否删除源文件
        :param notify (bool): 是否通知
        :param resolved_storage: 入口解析的主绑定+白名单集合
            （ResolvedStorageSet；兼容单 ResolvedStorage 直接调用），
            空时按当前配置解析
        """
        if isinstance(resolved_storage, ResolvedStorage):
            resolved_storage = ResolvedStorageSet(
                primary=resolved_storage, allowed=(resolved_storage,)
            )
        if resolved_storage is None:
            try:
                resolved_storage = self.__resolve_sync_del_storages(
                    getattr(configer, "sync_del_storage_id", None),
                    getattr(configer, "sync_del_storage_ids", None),
                )
            except Exception as e:
                logger.error(
                    f"【同步删除】{media_name} 存储绑定解析失败，拒绝删除: {e}"
                )
                return {
                    "msg": media_name,
                    "error_cnt": 1,
                    "warning_cnt": 0,
                    "status": "failed",
                    "media_name": media_name,
                }
        primary_storage = resolved_storage.primary
        executed_storages: List[ResolvedStorage] = []

        def _note_executed(storage: ResolvedStorage) -> None:
            if storage.ref not in [item.ref for item in executed_storages]:
                executed_storages.append(storage)

        if not media_type:
            logger.error(
                f"【同步删除】{media_name} 同步删除失败，未获取到媒体类型，请检查媒体是否刮削"
            )
            return {}

        year = None
        del_torrent_hashs = []
        stop_torrent_hashs = []
        error_cnt = 0
        torrent_error_cnt = 0
        warning_cnt = 0
        unverified_paths: List[str] = []
        delete_statuses: List[str] = []
        outcomes: List[DeleteOutcome] = []
        transfer_record_deleted = 0
        image = "https://emby.media/notificationicon.png"

        mp_media_path: Optional[Path] = None
        p115_root: Optional[str] = None
        if p115_library_path:
            _, sub_paths = PathUtils.get_p115_media_path(media_path, p115_library_path)
            if sub_paths:
                p115_root = sub_paths[2] if len(sub_paths) > 2 else None
                mp_media_path = Path(
                    media_path.replace(sub_paths[0], sub_paths[1]).replace("\\", "/")
                )
                media_path = media_path.replace(sub_paths[0], sub_paths[2]).replace(
                    "\\", "/"
                )

        media_path, media_path_final = PathUtils.get_media_file_paths_with_suffix(
            file_path=media_path,
            media_suffix=media_suffix,
        )

        if mp_media_path and mp_media_path.exists():
            logger.warn(
                f"【同步删除】转移路径 {media_path} 未被删除或重新生成，跳过处理"
            )
            return {}

        msg, transfer_history = self.__get_transfer_his(
            media_type=media_type,
            media_name=media_name,
            media_path=media_path,
            tmdb_id=tmdb_id,
            season_num=season_num,
            episode_num=episode_num,
        )

        if not msg:
            msg = media_name

        logger.info(f"【同步删除】正在同步删除 {msg}")

        if not transfer_history:
            # 大小写转换二次查询
            msg, transfer_history = self.__get_transfer_his(
                media_type=media_type,
                media_name=media_name,
                media_path=media_path_final,
                tmdb_id=tmdb_id,
                season_num=season_num,
                episode_num=episode_num,
            )
            if not msg:
                msg = media_name
            if not transfer_history:
                if p115_force_delete_files:
                    logger.warn(f"【同步删除】{media_name} 强制删除网盘媒体文件")
                    _note_executed(primary_storage)
                    outcome = self.__delete_p115_files(
                        storage=primary_storage.ref,
                        file_path=media_path,
                        media_name=media_name,
                        library_root=p115_root,
                        allow_dir=allow_dir,
                        storage_type=primary_storage.type,
                        storage_name=primary_storage.name,
                    )
                    delete_statuses.append(outcome.status)
                    outcomes.append(outcome)
                    if not outcome.ok:
                        error_cnt += 1
                    elif outcome.status == "unverified_absent":
                        warning_cnt += 1
                        unverified_paths.append(media_path)
                else:
                    logger.warn(
                        f"【同步删除】{media_type} {media_name} 未获取到可删除数据，请检查路径映射是否配置错误，请检查tmdbid获取是否正确"
                    )
                    return {}

        if transfer_history:
            logger.info(
                f"【同步删除】获取到 {len(transfer_history)} 条转移记录，开始同步删除"
            )
            for transferhis in transfer_history:
                title = transferhis.title
                if not title or title not in (media_name or ""):
                    logger.warn(
                        f"【同步删除】当前转移记录 {transferhis.id} {title} {transferhis.media_source}:{transferhis.media_id} 与删除媒体 {media_name} 不符，防误删，暂不自动删除"
                    )
                    error_cnt += 1
                    continue
                image = transferhis.image or image
                year = transferhis.year

                # 整理记录 dest_storage 判定：实例 ID 在白名单集合内放行并
                # 按 dest 自己的通道执行；类型别名归同类型条目/主绑定；
                # 集合外实例 ID 视为跨账号拒绝，防删错账号
                try:
                    dest_storage = resolve_dest_storage_in_set(
                        transferhis.dest_storage, resolved_storage
                    )
                except StorageBindingError as e:
                    logger.error(f"【同步删除】{media_name} {e}")
                    error_cnt += 1
                    continue
                dest_storage_ref = dest_storage.ref
                dest_storage_type = dest_storage.type
                dest_storage_name = dest_storage.name
                _note_executed(dest_storage)

                # 先精确清理网盘并复核，成功后才删转移记录；失败保留记录便于重试
                outcome = self.__delete_p115_files(
                    storage=dest_storage_ref,
                    file_path=transferhis.dest,
                    media_name=media_name,
                    library_root=p115_root,
                    allow_dir=allow_dir,
                    storage_type=dest_storage_type,
                    storage_name=dest_storage_name,
                )
                delete_statuses.append(outcome.status)
                outcomes.append(outcome)
                if not outcome.ok:
                    error_cnt += 1
                    continue
                if outcome.status == "unverified_absent":
                    # 未能确认源文件已删除：保留转移记录便于追溯与重试，
                    # 不继续删源文件/种子等后续动作
                    warning_cnt += 1
                    unverified_paths.append(transferhis.dest)
                    continue

                if not self._delete_transfer_history(transferhis.id):
                    error_cnt += 1
                    continue
                transfer_record_deleted += 1

                if del_source:
                    if (
                        transferhis.src
                        and Path(transferhis.src).suffix in settings.RMT_MEDIAEXT
                        and transferhis.src_storage == "local"
                        and transferhis.mode != "move"  # 如果是移动 -> 本地资源已经删除
                    ):
                        if Path(transferhis.src).exists():
                            logger.info(
                                f"【同步删除】源文件 {transferhis.src} 开始删除"
                            )
                            Path(transferhis.src).unlink(missing_ok=True)
                            logger.info(f"【同步删除】源文件 {transferhis.src} 已删除")
                            PathRemoveUtils.remove_parent_dir(
                                file_path=Path(transferhis.src),
                                mode=settings.RMT_MEDIAEXT,
                                func_type="【同步删除】",
                            )

                        if transferhis.download_hash:
                            try:
                                delete_flag, success_flag, handle_torrent_hashs = (
                                    self.handle_torrent(
                                        type=transferhis.type,
                                        src=transferhis.src,
                                        torrent_hash=transferhis.download_hash,
                                    )
                                )
                                if not success_flag:
                                    error_cnt += 1
                                    torrent_error_cnt += 1
                                else:
                                    if delete_flag:
                                        del_torrent_hashs += handle_torrent_hashs
                                    else:
                                        stop_torrent_hashs += handle_torrent_hashs
                            except Exception as e:
                                error_cnt += 1
                                torrent_error_cnt += 1
                                logger.error(
                                    f"【同步删除】删除种子失败：{str(e)}", exc_info=True
                                )

        # 目录级事件兜底：整理记录只覆盖部分集数时（记录被数据清理裁掉等），
        # 记录逐条删完后仍要清理目录内剩余的视频，避免 115 残留被增量扫描重新生成 STRM
        if (
            allow_dir
            and p115_force_delete_files
            and transfer_history
            and transfer_record_deleted
            and not error_cnt
        ):
            _note_executed(primary_storage)
            outcome = self.__cleanup_dir_leftovers(
                storage=primary_storage.ref,
                storage_type=primary_storage.type,
                storage_name=primary_storage.name,
                media_name=media_name,
                media_path=media_path,
                library_root=p115_root,
            )
            if outcome is not None:
                delete_statuses.append(outcome.status)
                outcomes.append(outcome)
                if not outcome.ok:
                    error_cnt += 1
                elif outcome.status == "unverified_absent":
                    warning_cnt += 1
                    unverified_paths.append(media_path)

        if error_cnt:
            logger.error(f"【同步删除】同步删除 {msg} 未完整完成，失败 {error_cnt} 项")
        elif warning_cnt:
            logger.warning(
                f"【同步删除】同步删除 {msg} 未确认完成，未确认 {warning_cnt} 项: "
                f"{unverified_paths}"
            )
        else:
            logger.info(f"【同步删除】同步删除 {msg} 完成！")

        media_type_enum = (
            MediaType.MOVIE if media_type in ["Movie", "MOV"] else MediaType.TV
        )

        result = {
            "msg": msg,
            "transfer_history": transfer_history,
            "del_torrent_hashs": del_torrent_hashs,
            "stop_torrent_hashs": stop_torrent_hashs,
            "error_cnt": error_cnt,
            "warning_cnt": warning_cnt,
            "delete_counts": aggregate_counts(outcomes),
            "transfer_record_deleted": transfer_record_deleted,
            "unverified_paths": unverified_paths,
            "status": aggregate_delete_status(delete_statuses)
            or ("failed" if error_cnt else "deleted"),
            "storage_id": primary_storage.ref if primary_storage.bound else None,
            "storage_ids": [
                item.ref for item in executed_storages if item.bound
            ],
            "storage_name": (
                "、".join(item.name for item in executed_storages)
                or primary_storage.name
            ),
            "image": image,
            "year": year,
            "media_type": media_type_enum,
            "tmdb_id": tmdb_id,
            "season_num": season_num,
            "episode_num": episode_num,
            "media_name": media_name,
        }

        if notify:
            backrop_image = (
                self.chain.obtain_specific_image(
                    mediaid=tmdb_id,
                    mtype=media_type_enum,
                    image_type=MediaImageType.Backdrop,
                    season=season_num,
                    episode=episode_num,
                )
                or image
            )

            stop_cnt = len(
                {h for h in stop_torrent_hashs if h not in set(del_torrent_hashs)}
            )
            title, text = build_sync_del_notification(
                i18n.translate,
                msg=msg,
                outcomes=outcomes,
                transfer_record_total=len(transfer_history)
                if transfer_history
                else 0,
                transfer_record_deleted=transfer_record_deleted,
                forced=not transfer_history,
                storage_name=(
                    "、".join(item.name for item in executed_storages)
                    or primary_storage.name
                ),
                storage_bound=primary_storage.bound,
                del_torrent_cnt=len(set(del_torrent_hashs)),
                stop_torrent_cnt=stop_cnt,
                torrent_error_cnt=torrent_error_cnt,
                error_cnt=error_cnt,
                warning_cnt=warning_cnt,
                unverified_paths=unverified_paths,
                time_str=strftime("%Y-%m-%d %H:%M:%S", localtime(time())),
            )
            post_message(
                mtype=MessageType.Plugin,
                title=title,
                image=backrop_image,
                text=text,
            )

        if error_cnt and not warning_cnt:
            logger.warning("【同步删除】存在失败项，不写入同步删除历史")
        else:
            # 未确认也写历史并标 status=unverified_absent，便于事后追溯，
            # 不再出现「历史里是成功、源文件还在」
            self._save_sync_del_history(result)

        return result

    def _save_sync_del_history(self, result: Dict[str, Any]):
        """
        保存同步删除历史记录

        :param result (Dict): 同步删除结果
        """
        if not result:
            logger.warning("【同步删除】历史记录保存失败：result 为空")
            return

        try:
            history = configer.get_plugin_data(key="sync_del_history") or []
            poster_image = self.chain.obtain_specific_image(
                mediaid=result.get("tmdb_id"),
                mtype=result.get("media_type"),
                image_type=MediaImageType.Poster,
            ) or result.get("image", "https://emby.media/notificationicon.png")

            history_item = {
                "type": result.get("media_type").value
                if result.get("media_type")
                else "未知",
                "title": result.get("media_name", ""),
                "year": result.get("year"),
                "path": result.get("msg", ""),
                "season": result.get("season_num")
                if result.get("season_num") and str(result.get("season_num")).isdigit()
                else None,
                "episode": result.get("episode_num")
                if result.get("episode_num")
                and str(result.get("episode_num")).isdigit()
                else None,
                "image": poster_image,
                "status": result.get("status") or "deleted",
                "delete_counts": result.get("delete_counts") or {},
                "storage_id": result.get("storage_id"),
                "storage_name": result.get("storage_name"),
                "del_time": strftime("%Y-%m-%d %H:%M:%S", localtime(time())),
                "unique": f"{result.get('media_name', '')}:{result.get('tmdb_id', '')}:{strftime('%Y-%m-%d %H:%M:%S', localtime(time()))}",
            }
            history.append(history_item)
            configer.save_plugin_data(key="sync_del_history", value=history)
            logger.info(
                f"【同步删除】历史记录已保存：{history_item.get('title')} (TMDB ID: {result.get('tmdb_id')})"
            )
        except Exception as e:
            logger.error(f"【同步删除】保存历史记录失败: {e}", exc_info=True)
