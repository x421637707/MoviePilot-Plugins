# 本地魔改版 v2.8：修复 H&R 限速读取 TR 当前限速报错，H&R 限速不再受「仅 MoviePilot 任务」限制
import re
import threading
import time
from datetime import datetime, timedelta
from typing import List, Tuple, Dict, Any, Optional

import pytz
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.core.config import settings
from app.helper.downloader import DownloaderHelper
from app.log import logger
from app.plugins import _PluginBase
from app.schemas import NotificationType, ServiceInfo
from app.utils.string import StringUtils

lock = threading.Lock()


class TorrentRemover(_PluginBase):
    # 插件名称
    plugin_name = "自动删种（X魔改版）"
    # 插件描述
    plugin_desc = "自动删除下载器中的下载任务（本地魔改：新增排除标签，命中则跳过不删；H&R 任务做种达标后删除种子及文件；H&R 做种任务上传限速）（基于 jxxghp 官方版魔改）。"
    # 插件图标
    plugin_icon = "delete.jpg"
    # 插件版本
    plugin_version = "2.8"
    # 插件作者
    plugin_author = "x421637707"
    # 作者主页
    author_url = "https://github.com/x421637707"
    # 插件配置项ID前缀
    plugin_config_prefix = "torrentremover_"
    # 加载顺序
    plugin_order = 8
    # 可使用的用户级别
    auth_level = 2

    # 私有属性
    _event = threading.Event()
    _scheduler = None
    _enabled = False
    _onlyonce = False
    _notify = False
    # pause/delete
    _downloaders = []
    _action = "pause"
    _cron = None
    _samedata = False
    _mponly = False
    _size = None
    _ratio = None
    _time = None
    _upspeed = None
    _labels = None
    _exclude_labels = None
    _hr_time = None
    _hr_label = "H&R"
    _hr_upload_limit = None
    _pathkeywords = None
    _trackerkeywords = None
    _errorkeywords = None
    _torrentstates = None
    _trtorrentstates = None
    _torrentcategorys = None

    def init_plugin(self, config: dict = None):

        if config:
            self._enabled = config.get("enabled")
            self._onlyonce = config.get("onlyonce")
            self._notify = config.get("notify")
            self._downloaders = config.get("downloaders") or []
            self._action = config.get("action")
            self._cron = config.get("cron")
            self._samedata = config.get("samedata")
            self._mponly = config.get("mponly")
            self._size = config.get("size") or ""
            self._ratio = config.get("ratio")
            self._time = config.get("time")
            self._upspeed = config.get("upspeed")
            self._labels = config.get("labels") or ""
            self._exclude_labels = config.get("exclude_labels") or ""
            self._hr_time = config.get("hr_time") or ""
            self._hr_label = (config.get("hr_label") or "H&R").strip() or "H&R"
            self._hr_upload_limit = config.get("hr_upload_limit") or ""
            self._pathkeywords = config.get("pathkeywords") or ""
            self._trackerkeywords = config.get("trackerkeywords") or ""
            self._errorkeywords = config.get("errorkeywords") or ""
            self._torrentstates = config.get("torrentstates") or ""
            self._trtorrentstates = config.get("trtorrentstates") or ""
            self._torrentcategorys = config.get("torrentcategorys") or ""

        self.stop_service()

        if self.get_state() or self._onlyonce:
            if self._onlyonce:
                self._scheduler = BackgroundScheduler(timezone=settings.TZ)
                logger.info(f"自动删种服务启动，立即运行一次")
                self._scheduler.add_job(func=self.delete_torrents, trigger='date',
                                        run_date=datetime.now(
                                            tz=pytz.timezone(settings.TZ)) + timedelta(seconds=3)
                                        )
                # 关闭一次性开关
                self._onlyonce = False
                # 保存设置
                self.update_config({
                    "enabled": self._enabled,
                    "notify": self._notify,
                    "onlyonce": self._onlyonce,
                    "action": self._action,
                    "cron": self._cron,
                    "downloaders": self._downloaders,
                    "samedata": self._samedata,
                    "mponly": self._mponly,
                    "size": self._size,
                    "ratio": self._ratio,
                    "time": self._time,
                    "upspeed": self._upspeed,
                    "labels": self._labels,
                    "exclude_labels": self._exclude_labels,
                    "hr_time": self._hr_time,
                    "hr_label": self._hr_label,
                    "hr_upload_limit": self._hr_upload_limit,
                    "pathkeywords": self._pathkeywords,
                    "trackerkeywords": self._trackerkeywords,
                    "errorkeywords": self._errorkeywords,
                    "torrentstates": self._torrentstates,
                    "trtorrentstates": self._trtorrentstates,
                    "torrentcategorys": self._torrentcategorys

                })
                if self._scheduler.get_jobs():
                    # 启动服务
                    self._scheduler.print_jobs()
                    self._scheduler.start()

    def get_state(self) -> bool:
        return True if self._enabled and self._cron and self._downloaders else False

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        pass

    def get_api(self) -> List[Dict[str, Any]]:
        pass

    def get_service(self) -> List[Dict[str, Any]]:
        """
        注册插件公共服务
        [{
            "id": "服务ID",
            "name": "服务名称",
            "trigger": "触发器：cron/interval/date/CronTrigger.from_crontab()",
            "func": self.xxx,
            "kwargs": {} # 定时器参数
        }]
        """
        if self.get_state():
            return [{
                "id": "TorrentRemover",
                "name": "自动删种服务",
                "trigger": CronTrigger.from_crontab(self._cron),
                "func": self.delete_torrents,
                "kwargs": {}
            }]
        return []

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        return [
            {
                'component': 'VForm',
                'content': [
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'enabled',
                                            'label': '启用插件',
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'notify',
                                            'label': '发送通知',
                                        }
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VCronField',
                                        'props': {
                                            'model': 'cron',
                                            'label': '执行周期',
                                            'placeholder': '0 */12 * * *'
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 6
                                },
                                'content': [
                                    {
                                        'component': 'VSelect',
                                        'props': {
                                            'model': 'action',
                                            'label': '动作',
                                            'items': [
                                                {'title': '暂停', 'value': 'pause'},
                                                {'title': '删除种子', 'value': 'delete'},
                                                {'title': '删除种子和文件', 'value': 'deletefile'}
                                            ]
                                        }
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12
                                },
                                'content': [
                                    {
                                        'component': 'VSelect',
                                        'props': {
                                            'multiple': True,
                                            'chips': True,
                                            'clearable': True,
                                            'model': 'downloaders',
                                            'label': '下载器',
                                            'items': [{"title": config.name, "value": config.name}
                                                      for config in DownloaderHelper().get_configs().values()]
                                        }
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'size',
                                            'label': '种子大小（GB）',
                                            'placeholder': '例如1-10'
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'ratio',
                                            'label': '分享率',
                                            'placeholder': ''
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'time',
                                            'label': '做种时间（小时）',
                                            'placeholder': ''
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'upspeed',
                                            'label': '平均上传速度',
                                            'placeholder': ''
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'labels',
                                            'label': '标签',
                                            'placeholder': '用,分隔多个标签'
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'exclude_labels',
                                            'label': '排除标签',
                                            'placeholder': '用,分隔多个标签，命中任一则跳过不删',
                                            'hint': '带这些标签的任务不会被删种（如 H&R 做种任务）',
                                            'persistent-hint': True
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'hr_label',
                                            'label': 'H&R 标签',
                                            'placeholder': 'H&R',
                                            'hint': '做种达标后删除种子及文件的标签，默认 H&R',
                                            'persistent-hint': True
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'hr_time',
                                            'label': 'H&R 达标做种时长（小时）',
                                            'placeholder': '例如72，留空不启用',
                                            'hint': '带 H&R 标签的任务做种满此时长后，删除种子及文件；只看时长，不看分享率',
                                            'persistent-hint': True
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'hr_upload_limit',
                                            'label': 'H&R 上传限速（KB/s）',
                                            'placeholder': '例如100，留空不限速',
                                            'hint': '带 H&R 标签且已是做种状态的任务，上传限速到该值',
                                            'persistent-hint': True
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'pathkeywords',
                                            'label': '保存路径关键词',
                                            'placeholder': '支持正式表达式'
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'trackerkeywords',
                                            'label': 'Tracker关键词',
                                            'placeholder': '支持正式表达式'
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'errorkeywords',
                                            'label': '错误信息关键词（TR）',
                                            'placeholder': '支持正式表达式，仅适用于TR'
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'torrentstates',
                                            'label': '任务状态（QB）',
                                            'placeholder': '用,分隔多个状态，仅适用于QB'
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'trtorrentstates',
                                            'label': '任务状态（TR）',
                                            'placeholder': '例如：6 或 seeding；多个用英文逗号分隔',
                                            'hint': 'TR状态：0/stopped停止，1/check_pending校验队列，2/checking校验中，3/download_pending下载队列，4/downloading下载中，5/seed_pending做种队列，6/seeding做种，error错误',
                                            'persistent-hint': True
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 6
                                },
                                'content': [
                                    {
                                        'component': 'VTextField',
                                        'props': {
                                            'model': 'torrentcategorys',
                                            'label': '任务分类',
                                            'placeholder': '用,分隔多个分类'
                                        }
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 4
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'samedata',
                                            'label': '处理辅种',
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 4
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'mponly',
                                            'label': '仅MoviePilot任务',
                                        }
                                    }
                                ]
                            },
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                    'md': 4
                                },
                                'content': [
                                    {
                                        'component': 'VSwitch',
                                        'props': {
                                            'model': 'onlyonce',
                                            'label': '立即运行一次',
                                        }
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                },
                                'content': [
                                    {
                                        'component': 'VAlert',
                                        'props': {
                                            'type': 'info',
                                            'variant': 'tonal',
                                            'text': '自动删种存在风险，如设置不当可能导致数据丢失！建议动作先选择暂停，确定条件正确后再改成删除。'
                                        }
                                    }
                                ]
                            }
                        ]
                    },
                    {
                        'component': 'VRow',
                        'content': [
                            {
                                'component': 'VCol',
                                'props': {
                                    'cols': 12,
                                },
                                'content': [
                                    {
                                        'component': 'VAlert',
                                        'props': {
                                            'type': 'info',
                                            'variant': 'tonal',
                                            'text': '任务状态（QB）字典：'
                                                    'downloading：正在下载-传输数据，'
                                                    'stalledDL：正在下载_未建立连接，'
                                                    'uploading：正在上传-传输数据，'
                                                    'stalledUP：正在上传-未建立连接，'
                                                    'error：暂停-发生错误，'
                                                    'pausedDL：暂停-下载未完成，'
                                                    'pausedUP：暂停-下载完成，'
                                                    'missingFiles：暂停-文件丢失，'
                                                    'checkingDL：检查中-下载未完成，'
                                                    'checkingUP：检查中-下载完成，'
                                                    'checkingResumeData：检查中-启动时恢复数据，'
                                                    'forcedDL：强制下载-忽略队列，'
                                                    'queuedDL：等待下载-排队，'
                                                    'forcedUP：强制上传-忽略队列，'
                                                    'queuedUP：等待上传-排队，'
                                                    'allocating：分配磁盘空间，'
                                                    'metaDL：获取元数据，'
                                                    'moving：移动文件，'
                                                    'unknown：未知状态'
                                        }
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }
        ], {
            "enabled": False,
            "notify": False,
            "onlyonce": False,
            "action": 'pause',
            'downloaders': [],
            "cron": '0 */12 * * *',
            "samedata": False,
            "mponly": False,
            "size": "",
            "ratio": "",
            "time": "",
            "upspeed": "",
            "labels": "",
            "exclude_labels": "",
            "hr_time": "",
            "hr_label": "H&R",
            "hr_upload_limit": "100",
            "pathkeywords": "",
            "trackerkeywords": "",
            "errorkeywords": "",
            "torrentstates": "",
            "trtorrentstates": "",
            "torrentcategorys": ""
        }

    def get_page(self) -> List[dict]:
        pass

    def stop_service(self):
        """
        退出插件
        """
        try:
            if self._scheduler:
                self._scheduler.remove_all_jobs()
                if self._scheduler.running:
                    self._event.set()
                    self._scheduler.shutdown()
                    self._event.clear()
                self._scheduler = None
        except Exception as e:
            print(str(e))

    @property
    def service_infos(self) -> Optional[Dict[str, ServiceInfo]]:
        """
        服务信息
        """
        if not self._downloaders:
            logger.warning("尚未配置下载器，请检查配置")
            return None

        services = DownloaderHelper().get_services(name_filters=self._downloaders)
        if not services:
            logger.warning("获取下载器实例失败，请检查配置")
            return None

        active_services = {}
        for service_name, service_info in services.items():
            if service_info.instance.is_inactive():
                logger.warning(f"下载器 {service_name} 未连接，请检查配置")
            else:
                active_services[service_name] = service_info

        if not active_services:
            logger.warning("没有已连接的下载器，请检查配置")
            return None

        return active_services

    def __get_downloader(self, name: str):
        """
        根据类型返回下载器实例
        """
        return self.service_infos.get(name).instance

    def __get_downloader_config(self, name: str):
        """
        根据类型返回下载器实例配置
        """
        return self.service_infos.get(name).config

    def delete_torrents(self):
        """
        定时删除下载器中的下载任务
        """
        for downloader in self._downloaders:
            try:
                with lock:
                    # 获取需删除种子列表
                    torrents = self.get_remove_torrents(downloader)
                    logger.info(f"自动删种任务 获取符合处理条件种子数 {len(torrents)}")
                    # 下载器
                    downlader_obj = self.__get_downloader(downloader)
                    # H&R 限速：带 H&R 标签且已是做种状态的任务，上传限速（本轮待删的不处理）
                    message_text = ""
                    hr_limit = self.__hr_upload_limit_kbps()
                    limited_count = 0
                    if hr_limit:
                        limited_count = self.limit_hr_upload_speed(
                            downloader, skip_ids={t.get("id") for t in torrents}
                        )
                    if self._action == "pause":
                        message_text = f"{downloader.title()} 共暂停{len(torrents)}个种子"
                        for torrent in torrents:
                            if self._event.is_set():
                                logger.info(f"自动删种服务停止")
                                return
                            text_item = f"{torrent.get('name')} " \
                                        f"来自站点：{torrent.get('site')} " \
                                        f"大小：{StringUtils.str_filesize(torrent.get('size'))}"
                            # 暂停种子
                            downlader_obj.stop_torrents(ids=[torrent.get("id")])
                            logger.info(f"自动删种任务 暂停种子：{text_item}")
                            message_text = f"{message_text}\n{text_item}"
                    elif self._action == "delete":
                        hr_count = len([t for t in torrents if t.get("delete_file")])
                        message_text = f"{downloader.title()} 共删除{len(torrents)}个种子"
                        if hr_count:
                            message_text = f"{message_text}（其中 H&R 达标{hr_count}个，删除种子及文件）"
                        for torrent in torrents:
                            if self._event.is_set():
                                logger.info(f"自动删种服务停止")
                                return
                            text_item = f"{torrent.get('name')} " \
                                        f"来自站点：{torrent.get('site')} " \
                                        f"大小：{StringUtils.str_filesize(torrent.get('size'))}"
                            # H&R 达标任务删除种子及文件，其余只删除种子
                            downlader_obj.delete_torrents(delete_file=bool(torrent.get("delete_file")),
                                                          ids=[torrent.get("id")])
                            logger.info(f"自动删种任务 删除种子：{text_item}")
                            message_text = f"{message_text}\n{text_item}"
                    elif self._action == "deletefile":
                        message_text = f"{downloader.title()} 共删除{len(torrents)}个种子及文件"
                        for torrent in torrents:
                            if self._event.is_set():
                                logger.info(f"自动删种服务停止")
                                return
                            text_item = f"{torrent.get('name')} " \
                                        f"来自站点：{torrent.get('site')} " \
                                        f"大小：{StringUtils.str_filesize(torrent.get('size'))}"
                            # 删除种子
                            downlader_obj.delete_torrents(delete_file=True,
                                                          ids=[torrent.get("id")])
                            logger.info(f"自动删种任务 删除种子及文件：{text_item}")
                            message_text = f"{message_text}\n{text_item}"
                    else:
                        continue
                    if limited_count:
                        limit_note = f"H&R 限速：已将{limited_count}个做种中的 H&R 任务上传限制为{hr_limit} KB/s"
                        message_text = f"{message_text}\n{limit_note}" if message_text else limit_note
                    if (torrents or limited_count) and message_text and self._notify:
                        self.post_message(
                            mtype=NotificationType.SiteMessage,
                            title=f"【自动删种任务完成】",
                            text=message_text
                        )
            except Exception as e:
                logger.error(f"自动删种任务异常：{str(e)}")

    @staticmethod
    def __has_exclude_label(torrent_labels: Any, exclude_labels: list) -> bool:
        """
        检查任务标签是否命中排除标签（qB 传逗号分隔字符串，TR 传列表）
        任一命中即返回 True（跳过不删）；解析异常按命中处理，宁可漏删不误删
        """
        if not exclude_labels:
            return False
        try:
            if isinstance(torrent_labels, str):
                labels = [t.strip() for t in torrent_labels.split(',') if t.strip()]
            else:
                labels = [str(t).strip() for t in (torrent_labels or []) if str(t).strip()]
            return any(label in labels for label in exclude_labels)
        except Exception:
            return True

    @staticmethod
    def __has_hr_label(torrent_labels: Any, hr_label: str) -> bool:
        """
        检查任务标签是否带有 H&R 标签；解析异常按不带处理，宁可漏删不误删。
        """
        if not hr_label:
            return False
        try:
            if isinstance(torrent_labels, str):
                labels = [t.strip() for t in torrent_labels.split(',') if t.strip()]
            else:
                labels = [str(t).strip() for t in (torrent_labels or []) if str(t).strip()]
            return hr_label in labels
        except Exception:
            return False

    def __hr_threshold_seconds(self) -> Optional[float]:
        """
        解析 H&R 达标做种时长（小时）为秒数；未配置或格式错误时返回 None 表示不启用。
        """
        if self._hr_time is None or str(self._hr_time).strip() == "":
            return None
        try:
            hours = float(str(self._hr_time).strip())
        except (TypeError, ValueError):
            logger.warning(f"[TorrentRemover] H&R 达标做种时长格式错误：{self._hr_time}，已忽略")
            return None
        if hours <= 0:
            return None
        return hours * 3600

    @staticmethod
    def __hr_seeding_seconds(torrent: Any, downloader_type: str) -> Optional[int]:
        """
        计算 H&R 任务的做种时长（秒）；未完成下载时返回 None，不参与达标判断。
        """
        date_now = int(time.mktime(datetime.now().timetuple()))
        if downloader_type == "qbittorrent":
            completion_on = getattr(torrent, "completion_on", 0) or 0
            if completion_on <= 0:
                return None
            return date_now - int(completion_on)
        date_done = getattr(torrent, "done_date", None) or getattr(torrent, "date_done", None)
        if not date_done:
            return None
        try:
            done_ts = int(time.mktime(date_done.timetuple()))
        except Exception:
            return None
        return date_now - done_ts

    def __get_hr_torrent(self, torrent: Any, downloader_type: str) -> Optional[dict]:
        """
        检查 H&R 任务是否做种达标；达标返回带删文件标记的待删项，否则返回 None。
        """
        threshold = self.__hr_threshold_seconds()
        if threshold is None:
            return None
        seeding_time = self.__hr_seeding_seconds(torrent, downloader_type)
        if seeding_time is None or seeding_time < threshold:
            return None
        if downloader_type == "qbittorrent":
            return {
                "id": torrent.hash,
                "name": torrent.name,
                "site": StringUtils.get_url_sld(torrent.tracker),
                "size": torrent.size,
                "delete_file": True
            }
        return {
            "id": torrent.hashString,
            "name": torrent.name,
            "site": torrent.trackers[0].get("sitename") if torrent.trackers else "",
            "size": torrent.total_size,
            "delete_file": True
        }

    def __hr_upload_limit_kbps(self) -> Optional[int]:
        """
        解析 H&R 上传限速（KB/s）；未配置或格式错误时返回 None 表示不限速。
        """
        if self._hr_upload_limit is None or str(self._hr_upload_limit).strip() == "":
            return None
        try:
            limit = int(float(str(self._hr_upload_limit).strip()))
        except (TypeError, ValueError):
            logger.warning(f"[TorrentRemover] H&R 上传限速格式错误：{self._hr_upload_limit}，已忽略")
            return None
        if limit <= 0:
            return None
        return limit

    @staticmethod
    def __is_seeding(torrent: Any, downloader_type: str) -> bool:
        """
        检查任务是否已是做种状态：TR 看 status 为 6（seeding），QB 看 state 为 uploading/stalledUP。
        """
        if downloader_type == "qbittorrent":
            return str(getattr(torrent, "state", "") or "") in ("uploading", "stalledUP")
        status = getattr(torrent, "status", None)
        return status in (6, "6", "seeding")

    @staticmethod
    def __current_upload_limit_kbps(torrent: Any, downloader_type: str) -> Optional[int]:
        """
        读取任务当前已生效的上传限速（KB/s）；未限速返回 None。
        """
        if downloader_type == "qbittorrent":
            up_limit = getattr(torrent, "up_limit", 0) or 0
            if up_limit > 0:
                return int(up_limit) // 1024
            return None
        # Transmission：MoviePilot 查询字段里只有 uploadLimit（KB/s，0 表示不限速），
        # 没有 uploadLimited，直接读 upload_limited 属性会抛 KeyError，这里只认 uploadLimit
        limit = None
        if hasattr(torrent, "get"):
            limit = torrent.get("uploadLimit")
        if limit is None:
            for attr in ("uploadLimit", "upload_limit"):
                try:
                    limit = getattr(torrent, attr, None)
                except Exception:
                    limit = None
                if limit is not None:
                    break
        if limit is None:
            return None
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            return None
        return limit if limit > 0 else None

    @staticmethod
    def __set_upload_limit(downloader_obj: Any, downloader_type: str, torrent_id: str, limit_kbps: int):
        """
        给单个任务设置上传限速：TR 用 change_torrent，QB 用 torrents_set_upload_limit。
        """
        if downloader_type == "qbittorrent":
            downloader_obj.qbc.torrents_set_upload_limit(torrent_hashes=torrent_id,
                                                         limit=limit_kbps * 1024)
        else:
            downloader_obj.trc.change_torrent(ids=torrent_id,
                                              uploadLimit=limit_kbps,
                                              uploadLimited=True)

    def limit_hr_upload_speed(self, downloader: str, skip_ids: Optional[set] = None) -> int:
        """
        给带 H&R 标签且已是做种状态的任务设置上传限速；已限到目标值的不重复设置。
        H&R 限速不受「仅处理 MoviePilot 任务」（mponly）限制：手动加入但带 H&R 标签的任务同样限速。
        返回本次新限速的任务数。
        """
        limit = self.__hr_upload_limit_kbps()
        if limit is None or not self._hr_label:
            return 0
        downloader_obj = self.__get_downloader(downloader)
        downloader_config = self.__get_downloader_config(downloader)
        if self._labels:
            tags = self._labels.split(',')
        else:
            tags = []
        torrents, error_flag = downloader_obj.get_torrents(tags=tags or None)
        if error_flag or not torrents:
            return 0
        skip_ids = skip_ids or set()
        is_qb = downloader_config.type == "qbittorrent"
        count = 0
        for torrent in torrents:
            try:
                torrent_id = torrent.hash if is_qb else torrent.hashString
                if torrent_id in skip_ids:
                    continue
                torrent_labels = torrent.get("tags") if is_qb else getattr(torrent, "labels", None)
                if not self.__has_hr_label(torrent_labels, self._hr_label):
                    continue
                if not self.__is_seeding(torrent, downloader_config.type):
                    continue
                if self.__current_upload_limit_kbps(torrent, downloader_config.type) == limit:
                    continue
                self.__set_upload_limit(downloader_obj, downloader_config.type, torrent_id, limit)
                logger.info(f"[TorrentRemover] H&R 限速：{torrent.name} 上传限制为{limit} KB/s")
                count += 1
            except Exception as e:
                logger.warning(f"[TorrentRemover] H&R 限速失败：{getattr(torrent, 'name', '')}，{str(e)}")
        return count

    def __get_qb_torrent(self, torrent: Any) -> Optional[dict]:
        """
        检查QB下载任务是否符合条件
        """
        # 完成时间
        date_done = torrent.completion_on if torrent.completion_on > 0 else torrent.added_on
        # 现在时间
        date_now = int(time.mktime(datetime.now().timetuple()))
        # 做种时间
        torrent_seeding_time = date_now - date_done if date_done else 0
        # 平均上传速度
        torrent_upload_avs = torrent.uploaded / torrent_seeding_time if torrent_seeding_time else 0
        # 大小 单位：GB
        sizes = self._size.split('-') if self._size else []
        minsize = float(sizes[0]) * 1024 * 1024 * 1024 if sizes else 0
        maxsize = float(sizes[-1]) * 1024 * 1024 * 1024 if sizes else 0
        # 分享率
        if self._ratio and torrent.ratio <= float(self._ratio):
            return None
        # 做种时间 单位：小时
        if self._time and torrent_seeding_time <= float(self._time) * 3600:
            return None
        # 文件大小
        if self._size and (torrent.size >= int(maxsize) or torrent.size <= int(minsize)):
            return None
        if self._upspeed and torrent_upload_avs >= float(self._upspeed) * 1024:
            return None
        if self._pathkeywords and not re.findall(self._pathkeywords, torrent.save_path, re.I):
            return None
        if self._trackerkeywords and not re.findall(self._trackerkeywords, torrent.tracker, re.I):
            return None
        if self._torrentstates and torrent.state not in self._torrentstates:
            return None
        if self._torrentcategorys and (not torrent.category or torrent.category not in self._torrentcategorys):
            return None
        return {
            "id": torrent.hash,
            "name": torrent.name,
            "site": StringUtils.get_url_sld(torrent.tracker),
            "size": torrent.size,
            "delete_file": False
        }

    def __get_tr_torrent(self, torrent: Any) -> Optional[dict]:
        """
        检查TR下载任务是否符合条件
        """
        # TR状态
        if self._trtorrentstates:
            tr_state_map = {
                "0": "stopped",
                "1": "check_pending",
                "2": "checking",
                "3": "download_pending",
                "4": "downloading",
                "5": "seed_pending",
                "6": "seeding",
            }
            tr_states = [item.strip().lower() for item in self._trtorrentstates.split(",") if item.strip()]
            expected_states = {tr_state_map.get(state, state) for state in tr_states}
            torrent_status = str(getattr(torrent, "status", "")).lower()
            torrent_error = bool(getattr(torrent, "error", 0) or getattr(torrent, "error_string", ""))
            # TR 没有失败状态，失败通过 error/error_string 判断。
            if torrent_status not in expected_states and not ("error" in expected_states and torrent_error):
                return None
        # 完成时间
        date_done = getattr(torrent, "done_date", None) or getattr(torrent, "date_done", None) \
            or getattr(torrent, "added_date", None) or getattr(torrent, "date_added", None)
        # 现在时间
        date_now = int(time.mktime(datetime.now().timetuple()))
        # 做种时间
        torrent_seeding_time = date_now - int(time.mktime(date_done.timetuple())) if date_done else 0
        # 分享率
        torrent_ratio = getattr(torrent, "upload_ratio", None)
        if torrent_ratio is None:
            torrent_ratio = getattr(torrent, "ratio", 0)
        torrent_size = getattr(torrent, "total_size", 0)
        torrent_uploaded = torrent_ratio * torrent_size
        # 平均上传速度
        torrent_upload_avs = torrent_uploaded / torrent_seeding_time if torrent_seeding_time else 0
        # 大小 单位：GB
        sizes = self._size.split("-") if self._size else []
        minsize = float(sizes[0]) * 1024 * 1024 * 1024 if sizes else 0
        maxsize = float(sizes[-1]) * 1024 * 1024 * 1024 if sizes else 0
        # 分享率
        if self._ratio and torrent_ratio <= float(self._ratio):
            return None
        if self._time and torrent_seeding_time <= float(self._time) * 3600:
            return None
        if self._size and (torrent_size >= int(maxsize) or torrent_size <= int(minsize)):
            return None
        if self._upspeed and torrent_upload_avs >= float(self._upspeed) * 1024:
            return None
        if self._pathkeywords and not re.findall(self._pathkeywords, getattr(torrent, "download_dir", ""), re.I):
            return None
        if self._trackerkeywords:
            if not torrent.trackers:
                return None
            else:
                tacker_key_flag = False
                for tracker in torrent.trackers:
                    if re.findall(self._trackerkeywords, tracker.get("announce", ""), re.I):
                        tacker_key_flag = True
                        break
                if not tacker_key_flag:
                    return None
        if self._errorkeywords and not re.findall(self._errorkeywords, torrent.error_string, re.I):
            return None
        return {
            "id": torrent.hashString,
            "name": torrent.name,
            "site": torrent.trackers[0].get("sitename") if torrent.trackers else "",
            "size": torrent.total_size,
            "delete_file": False
        }

    def get_remove_torrents(self, downloader: str):
        """
        获取自动删种任务种子
        """
        remove_torrents = []
        # 下载器对象
        downloader_obj = self.__get_downloader(downloader)
        downloader_config = self.__get_downloader_config(downloader)
        # 标签
        if self._labels:
            tags = self._labels.split(',')
        else:
            tags = []
        if self._mponly:
            tags.append(settings.TORRENT_TAG)
        # 排除标签：任务带任一排除标签时跳过不删（在逐任务匹配中处理）
        exclude_labels = [t.strip() for t in (self._exclude_labels or "").split(',') if t.strip()]
        # 查询种子
        torrents, error_flag = downloader_obj.get_torrents(tags=tags or None)
        if error_flag:
            return []
        # 处理种子
        for torrent in torrents:
            is_qb = downloader_config.type == "qbittorrent"
            torrent_labels = torrent.get("tags") if is_qb else getattr(torrent, "labels", None)
            # H&R 任务：做种达标后删除种子及文件，不达标继续受保护；本轮不进入普通删除判断
            if self._action in ("delete", "deletefile") and self.__has_hr_label(torrent_labels, self._hr_label):
                item = self.__get_hr_torrent(torrent, downloader_config.type)
                if item:
                    remove_torrents.append(item)
                continue
            if self.__has_exclude_label(torrent_labels, exclude_labels):
                continue
            item = self.__get_qb_torrent(torrent) if is_qb else self.__get_tr_torrent(torrent)
            if not item:
                continue
            remove_torrents.append(item)
        # 处理辅种
        if self._samedata and remove_torrents:
            remove_ids = [t.get("id") for t in remove_torrents]
            remove_torrents_plus = []
            for remove_torrent in remove_torrents:
                name = remove_torrent.get("name")
                size = remove_torrent.get("size")
                for torrent in torrents:
                    if downloader_config.type == "qbittorrent":
                        plus_id = torrent.hash
                        plus_name = torrent.name
                        plus_size = torrent.size
                        plus_site = StringUtils.get_url_sld(torrent.tracker)
                    else:
                        plus_id = torrent.hashString
                        plus_name = torrent.name
                        plus_size = torrent.total_size
                        plus_site = torrent.trackers[0].get("sitename") if torrent.trackers else ""
                    # 比对名称和大小
                    if plus_name == name \
                            and plus_size == size \
                            and plus_id not in remove_ids:
                        remove_torrents_plus.append(
                            {
                                "id": plus_id,
                                "name": plus_name,
                                "site": plus_site,
                                "size": plus_size,
                                "delete_file": False
                            }
                        )
            if remove_torrents_plus:
                remove_torrents.extend(remove_torrents_plus)
        return remove_torrents
