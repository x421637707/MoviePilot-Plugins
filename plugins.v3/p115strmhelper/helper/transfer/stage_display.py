"""
把整理覆盖使用的暂存/备份临时名还原成正式目标文件名。

MoviePilot 覆盖同名文件时，会先把新文件上传到同目录下的临时名
（本地存储为 .mp-stage-<hash>，远端存储为 mp-stage-<hash><后缀>），
校验后再改名为正式文件名并替换旧文件。上传插件拿到的目标名因此是
临时名，这里通过宿主整理步骤记录反查该临时名最终对应的正式文件名，
只用于日志与通知展示，不影响真实上传使用的文件名。
"""

from pathlib import PurePosixPath
from re import compile as re_compile
from typing import Optional

from sqlalchemy import select

from app.db.base import DbOper
from app.db.models.transferexecutionstep import TransferExecutionStep
from app.sdk.logging import logger

# 与宿主 build_transfer_overwrite_paths 的命名规则保持一致：
# 本地存储 .mp-stage-<24位哈希>（无后缀），远端存储 mp-stage-<24位哈希><后缀>
_TEMP_NAME_PATTERN = re_compile(
    r"^\.?mp-(?:stage|backup)-[0-9a-f]{8,}(?:\.[^.]+)?$"
)
# 暂存、提升、备份三类步骤的意图都指向本次覆盖整理的目标路径
_OVERWRITE_KINDS = (
    "stage_overwrite_target",
    "promote_overwrite_target",
    "backup_overwrite_target",
)
# 覆盖裁决步骤的意图里保存的是正式目标路径
_DECISION_KINDS = ("resolve_overwrite", "resolve_leaf_overwrite")
# 只查最近的步骤记录，避免无界扫描历史
_CANDIDATE_LIMIT = 500


def is_temp_name(name: str) -> bool:
    """
    判断文件名是否为整理覆盖的暂存或备份临时名

    :param name: 文件名（不含目录）
    :return: 是临时名返回 True
    """
    return bool(name) and bool(_TEMP_NAME_PATTERN.match(name))


def _basename(path: Optional[str]) -> Optional[str]:
    """
    取路径的文件名部分，空值返回 None
    """
    if not path:
        return None
    return PurePosixPath(str(path)).name or None


class TransferStageNameOper(DbOper):
    """
    只读查询宿主整理步骤，解析覆盖临时名对应的正式文件名
    """

    def resolve(self, temp_path: str) -> Optional[str]:
        """
        按临时名的完整路径反查正式文件名

        :param temp_path: 暂存或备份文件的完整路径
        :return: 正式文件名，未匹配到返回 None
        """
        return self._execute_sync_query(
            lambda session: self._resolve_in_session(session, temp_path)
        )

    @classmethod
    def _resolve_in_session(cls, session, temp_path: str) -> Optional[str]:
        """
        在给定开关会话内查询整理步骤并解析正式文件名
        """
        rows = session.execute(
            select(
                TransferExecutionStep.task_id,
                TransferExecutionStep.kind,
                TransferExecutionStep.intent_payload,
            )
            .where(TransferExecutionStep.kind.in_(_OVERWRITE_KINDS))
            .order_by(TransferExecutionStep.id.desc())
            .limit(_CANDIDATE_LIMIT)
        ).all()
        for task_id, kind, intent in rows:
            if not isinstance(intent, dict):
                continue
            final = None
            if kind == "stage_overwrite_target":
                if intent.get("target_path") != temp_path:
                    continue
                final = cls._decision_target(session, task_id, intent)
            elif kind == "promote_overwrite_target":
                # 提升步骤：source_path 是暂存名，target_path 是正式目标
                if intent.get("source_path") != temp_path:
                    continue
                final = intent.get("target_path")
            else:
                # 备份步骤：target_path 是备份名，source_path 是原正式目标
                if intent.get("target_path") != temp_path:
                    continue
                final = intent.get("source_path")
            name = _basename(final)
            if name:
                return name
        return None

    @staticmethod
    def _decision_target(session, task_id: str, stage_intent: dict) -> Optional[str]:
        """
        用同一冻结源和存储找到覆盖裁决步骤记录的正式目标路径
        """
        source = stage_intent.get("source")
        target_storage = stage_intent.get("target_storage")
        rows = session.execute(
            select(TransferExecutionStep.intent_payload).where(
                TransferExecutionStep.task_id == task_id,
                TransferExecutionStep.kind.in_(_DECISION_KINDS),
            )
        ).scalars().all()
        for intent in rows:
            if not isinstance(intent, dict):
                continue
            if (
                intent.get("target_path")
                and intent.get("target_storage") == target_storage
                and intent.get("source") == source
            ):
                return intent.get("target_path")
        return None


def resolve_display_name(target_name: str, target_dir_path: Optional[str]) -> str:
    """
    返回日志与通知使用的展示文件名：整理覆盖临时名会还原成正式文件名

    :param target_name: 本次上传实际使用的目标文件名
    :param target_dir_path: 目标目录路径，用于拼接临时名完整路径
    :return: 展示用文件名，非临时名或解析失败时原样返回
    """
    if not target_dir_path or not is_temp_name(target_name):
        return target_name
    temp_path = (PurePosixPath(str(target_dir_path)) / target_name).as_posix()
    try:
        resolved = TransferStageNameOper().resolve(temp_path)
    except Exception as e:
        logger.warn(f"【整理暂存名】反查正式文件名失败，仍按临时名显示: {e}")
        return target_name
    if not resolved:
        logger.info(f"【整理暂存名】未找到临时名对应的正式文件名: {target_name}")
        return target_name
    logger.info(f"【整理暂存名】{target_name} 对应正式文件名: {resolved}")
    return resolved
