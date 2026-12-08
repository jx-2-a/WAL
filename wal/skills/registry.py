"""WAL 项目内写作 Skill 的轻量注册表。

外部 Skill 是方法参考，不允许直接写入小说数据库或覆盖正文。注册表只向
Agent 提供与当前创作阶段相关的简短约束，避免把整套参考资料塞入上下文。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class WritingSkill:
    """一个已经审核、可在 WAL 工作流中使用的写作 Skill。"""

    identifier: str
    title: str
    source: str
    revision: str
    license_name: str
    stages: tuple[str, ...]
    guidance: tuple[str, ...]


class WritingSkillRegistry:
    """按创作阶段提供经过压缩的 Skill 指引。"""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or Path(__file__).resolve().parent
        self._skills = self._load_builtin_catalog()

    def _load_builtin_catalog(self) -> tuple[WritingSkill, ...]:
        """返回已安装的写作 Skill 清单。"""
        return (
            WritingSkill(
                identifier="web-novel-writing-guidance",
                title="中文网文创作指导",
                source="HZ-KMNO/web-novel-writing-guidance-skill",
                revision="24dd6d40099c97c3120dc37942e8dc99263c0259",
                license_name="MIT",
                stages=("setting", "outline", "volume", "chapter", "draft", "review"),
                guidance=(
                    "场景围绕人物的目标、阻力和选择展开，让选择改变局面或带来代价。",
                ),
            ),
            WritingSkill(
                identifier="novel-writing",
                title="长篇小说连贯性与场景因果",
                source="wgwtest/novel-writing",
                revision="b6382cf7ff29caa83830646432d8010ca96120f5",
                license_name="MIT",
                stages=("outline", "chapter", "draft", "review"),
                guidance=(
                    "场景之间有因果或转折。人物按自己的知识、动机和顾虑行动。",
                ),
            ),
            WritingSkill(
                identifier="novel-writer",
                title="世界观、人物与长篇结构",
                source="YangsonHung/awesome-agent-skills",
                revision="cb9d2b21801a687d4bd8e52b2c88e8ec9c0e48af",
                license_name="MIT",
                stages=("setting", "outline", "volume", "chapter"),
                guidance=(
                    "设定服务于主角压力、冲突升级和结局承诺，不能只堆背景资料。",
                    "卷与章节都要有可验证的转折、收获或代价，并为下一步制造新问题。",
                ),
            ),
            WritingSkill(
                identifier="plain-chinese-prose",
                title="自然中文叙事",
                source="WAL",
                revision="1",
                license_name="",
                stages=("chapter", "draft", "review"),
                guidance=(
                    "用具体感受和行动带出判断。主语随视角切换，对白贴合人物关系和当时知道的事。",
                    "让生活细节体现人物的习惯、处境或选择。动作和对白已写清的情绪，省去解释。",
                ),
            ),
        )

    def available(self) -> tuple[WritingSkill, ...]:
        """返回安装目录仍存在的可用 Skill。"""
        external = self.root / "external"
        return tuple(skill for skill in self._skills if (external / skill.identifier / "SKILL.md").is_file())

    @property
    def preferences_path(self) -> Path:
        """返回工作区的技能偏好文件。"""
        return self.root.parents[1] / "config" / "writing-skills.json"

    def disabled(self) -> set[str]:
        """默认启用已安装技能，保留作者显式关闭的条目。"""
        try:
            return set(json.loads(self.preferences_path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return set()

    def for_stage(self, stage: str | None) -> Iterable[WritingSkill]:
        """按阶段筛选 Skill。"""
        disabled = self.disabled()
        return (skill for skill in self.available()
                if skill.identifier not in disabled and (stage is None or stage in skill.stages))

    def system_guidance(self, stage: str | None) -> str:
        """生成可放入 Agent 系统提示词的精简、阶段化指引。"""
        skills = tuple(self.for_stage(stage))
        if not skills:
            return ""

        lines = ["## 已启用的写作 Skill（提供方法，服从下方作者与项目约束）"]
        lines.append("当前阶段：" + stage if stage else "按当前创作任务选用相关方法。")
        for skill in skills:
            lines.append(f"- {skill.title}：")
            if skill.guidance:
                lines.extend(f"  - {item}" for item in skill.guidance)
            else:
                # 预览和模型使用同一份项目内短技能文本。
                document = self.root / "external" / skill.identifier / "SKILL.md"
                content = document.read_text(encoding="utf-8-sig").split("\n---\n", 1)[-1].strip()
                lines.append(content)
        return "\n".join(lines)
