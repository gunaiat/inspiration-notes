"""Account defaults for the V3 writer. Requests snapshot these choices into the job itself."""

from contextlib import closing
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.auth import require_user
from app.database import connect
from app.local_access import PrivateInputRoute, require_local_request

router = APIRouter(
    prefix="/api/video-preferences", tags=["video"], dependencies=[Depends(require_local_request)],
    route_class=PrivateInputRoute,
)

Depth = Literal["concise", "standard", "detailed", "deep"]


class WritingStyle(BaseModel):
    """Closed vocabulary only. No free text from this account may enter a shared preset."""
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    layout: Literal["structured", "textbook", "compact"] = "structured"
    tables: Literal["auto", "prefer", "avoid"] = "prefer"
    explain_terms: bool = True
    annotate_code: bool = False
    keep_examples: bool = True
    summary: bool = True
    conclusion: bool = True
    timestamps: bool = False

    def requirements(self, brief: bool) -> str:
        return "\n".join((
            "遵循模板的主题和用途。排版有冲突时，优先采用以下偏好。只返回 Markdown 成稿。",
            {
                "structured": "按主题分节，每节先说明核心观点，再用短段、表格或有序步骤展开依据。",
                "textbook": "采用教材式叙述，从背景、定义和原理讲到应用与边界，用过渡句串起各节。",
                "compact": "使用简洁的小标题和短句，合并同类要点，省去过渡语与多层嵌套列表。",
            }[self.layout],
            {
                "prefer": "优先用 Markdown 表格归纳多组参数、命令或方案。比较多个对象时按维度分行、对象分列，表后解释选择依据。",
                "auto": "有清晰的共同维度时使用 Markdown 对比表，其他内容用段落或列表。",
                "avoid": "尽量不用表格。比较多个方案时按相同的维度分别列出要点。",
            }[self.tables],
            "表格必须有表头和分隔行，各行列数相同。缺少的数据写「未提及」，不猜测。操作步骤按顺序编号。",
            "保留术语的原始拼写，首次出现时依据原文简要解释。" if self.explain_terms else "原样保留专业术语，不额外扩展定义。",
            "完整保留可还原的代码并用原文支持的注释解释关键步骤。" if self.annotate_code else "保留原始代码和命令，不添加注释。",
            "保留原文的具体案例，说明条件、过程和结果。" if self.keep_examples else "相似案例合并，用一句话点明关键差别。",
            "精华速读遵循短文长度要求，不单列摘要和总结。" if brief else (
                ("标题后用「## 摘要」概括核心问题和结论。" if self.summary else "不写开头摘要，直接进入主题。")
                + ("在「## 总结」给出可执行的要点，与摘要互补。" if self.conclusion else "省略结尾总结。")
            ),
            "标题层级从二级逐层展开，不跳级。段落、列表、表格和代码块之间留空行。代码用带语言的围栏代码块。",
            "输出前核对各节的核心论据、数字、单位、前提和例外，合并重复段落。不要编造原话、代码、事实或案例。",
        ))


class Defaults(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    detail: Depth
    writing: WritingStyle


def _read(db: sqlite3.Connection, owner: str) -> Defaults:
    db.execute(
        """CREATE TABLE IF NOT EXISTS video_preferences (
            owner_id TEXT PRIMARY KEY REFERENCES auth_users(id) ON DELETE CASCADE,
            settings TEXT NOT NULL
        )"""
    )
    row = db.execute("SELECT settings FROM video_preferences WHERE owner_id=?", (owner,)).fetchone()
    return Defaults.model_validate_json(row[0]) if row else Defaults(revision=0, detail="standard", writing=WritingStyle())


@router.get("")
def get(x_expected_account: str = Header(), owner: str = Depends(require_user)) -> Defaults:
    with closing(connect()) as db, db:
        return _read(db, owner)


@router.put("")
def save(payload: Defaults, x_expected_account: str = Header(), owner: str = Depends(require_user)) -> Defaults:
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if payload.revision != _read(db, owner).revision:
            raise HTTPException(409, "Preferences changed")
        result = payload.model_copy(update={"revision": payload.revision + 1})
        db.execute(
            """INSERT INTO video_preferences(owner_id, settings) VALUES (?,?)
               ON CONFLICT(owner_id) DO UPDATE SET settings=excluded.settings""",
            (owner, result.model_dump_json()),
        )
        return result
