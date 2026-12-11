"""媒体服务器（Emby / Jellyfin）只读取数客户端。

插件只读取媒体库条目、媒体源与媒体流信息，不对服务器做任何写操作。
"""

from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional

import requests

from app.sdk.logging import logger


class MediaServerError(RuntimeError):
    """媒体服务器访问失败。"""


class MediaServerClient:
    """按 Emby / Jellyfin 原生 API 读取媒体库条目。

    :param host: 服务器根地址，例如 http://192.168.1.10:8096
    :param apikey: 服务器 API Key
    :param username: 用于取库的用户名，留空时取服务器第一个用户
    :param server_type: 服务器类型，emby 或 jellyfin
    """

    # 单页拉取条目数量
    PAGE_SIZE = 200

    # 需要 Emby / Jellyfin 返回的条目字段
    ITEM_FIELDS = "Path,ProviderIds,MediaSources,MediaStreams,ProductionYear,PremiereDate,RunTimeTicks,SeriesName,SeriesId"

    def __init__(self, host: str, apikey: str, username: str = "", server_type: str = "emby") -> None:
        """保存连接参数并初始化会话。"""
        self.server_type = (server_type or "emby").strip().lower()
        raw_host = (host or "").strip().rstrip("/")
        if not raw_host:
            raise MediaServerError("媒体服务器地址为空")
        if not apikey:
            raise MediaServerError("媒体服务器 API Key 为空")
        # Emby 的 Web API 默认挂在 /emby 前缀下，Jellyfin 无此前缀
        if self.server_type == "emby" and not raw_host.endswith("/emby"):
            raw_host = f"{raw_host}/emby"
        self.host = raw_host
        self.apikey = apikey
        self.username = (username or "").strip()
        self._session = requests.Session()
        self._user_id: Optional[str] = None
        self._libraries: Optional[List[Dict[str, Any]]] = None

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None, timeout: int = 60) -> Any:
        """发起只读 GET 请求并返回 JSON。

        :param path: 以 / 开头的接口路径
        :param params: 附加查询参数
        :param timeout: 超时秒数
        :return: 服务器返回的 JSON 数据
        :raises MediaServerError: 请求失败或返回非 JSON 内容
        """
        query: Dict[str, Any] = {"api_key": self.apikey}
        if params:
            query.update(params)
        try:
            response = self._session.get(f"{self.host}{path}", params=query, timeout=timeout)
            response.raise_for_status()
            return response.json()
        except Exception as err:  # noqa: BLE001 - 统一转换为插件可读错误
            raise MediaServerError(f"请求 {path} 失败：{err}") from err

    def user_id(self) -> str:
        """返回取库使用的用户 ID，优先匹配配置的用户名。"""
        if self._user_id:
            return self._user_id
        users = self._get("/Users") or []
        if not isinstance(users, list) or not users:
            raise MediaServerError("媒体服务器未返回任何用户")
        matched = next(
            (user for user in users if self.username and str(user.get("Name") or "") == self.username),
            None,
        )
        target = matched or users[0]
        self._user_id = str(target.get("Id") or "")
        if not self._user_id:
            raise MediaServerError("无法获取媒体服务器用户 ID")
        if self.username and not matched:
            logger.warning(f"[洗版助手] 未找到用户 {self.username}，改用 {target.get('Name')}")
        return self._user_id

    def libraries(self) -> List[Dict[str, Any]]:
        """返回媒体库列表（含 ID、名称与集合类型）。"""
        if self._libraries is not None:
            return self._libraries
        views = self._get(f"/Users/{self.user_id()}/Views") or {}
        items = views.get("Items") if isinstance(views, dict) else None
        result: List[Dict[str, Any]] = []
        for item in items or []:
            name = str(item.get("Name") or "").strip()
            library_id = str(item.get("Id") or "").strip()
            if not name or not library_id:
                continue
            result.append(
                {
                    "id": library_id,
                    "name": name,
                    "collection_type": str(item.get("CollectionType") or "").strip().lower(),
                }
            )
        self._libraries = result
        return result

    def iter_items(
        self,
        library_id: str,
        item_types: str = "Movie",
        page_size: Optional[int] = None,
    ) -> Iterator[List[Dict[str, Any]]]:
        """按页迭代指定媒体库内的条目。

        :param library_id: 媒体库 ID
        :param item_types: 条目类型，电影为 Movie
        :param page_size: 每页数量，默认使用类常量
        :return: 逐页产出条目列表
        """
        start = 0
        size = page_size or self.PAGE_SIZE
        while True:
            payload = self._get(
                f"/Users/{self.user_id()}/Items",
                params={
                    "ParentId": library_id,
                    "Recursive": "true",
                    "IncludeItemTypes": item_types,
                    "Fields": self.ITEM_FIELDS,
                    "Limit": size,
                    "StartIndex": start,
                },
                timeout=180,
            ) or {}
            batch = payload.get("Items") or []
            if not batch:
                return
            yield batch
            total = int(payload.get("TotalRecordCount") or 0)
            start += len(batch)
            if start >= total:
                return


def extract_file_name(path: str) -> str:
    """从本地路径或 302 代理链接中取出真实文件名。

    :param path: 媒体源路径，可能是本地绝对路径或带 ?文件名的代理链接
    :return: 文件名，无法解析时返回空串
    """
    text = (path or "").strip()
    if not text:
        return ""
    if "?" in text:
        # MoviePilot 302 代理链接形如 http://host/d/xxx.mkv?/真实文件名.mkv
        tail = text.split("?", 1)[1].strip()
        if tail:
            text = tail
    text = text.split("#", 1)[0]
    file_name = text.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return file_name.strip()
