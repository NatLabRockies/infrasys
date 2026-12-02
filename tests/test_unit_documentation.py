"""Keep the unit guide's examples and displayed output in sync."""

import re
from pathlib import Path


def test_unit_guide_examples(capsys):
    guide = Path(__file__).resolve().parents[1] / "docs/reference/units.md"
    text = guide.read_text(encoding="utf-8")
    examples = re.findall(r"```python\n(.*?)\n```\n\n```text\n(.*?)\n```", text, re.DOTALL)
    assert examples and len(examples) == text.count("```python\n")

    for source, expected in examples:
        exec(compile(source, str(guide), "exec"), {})
        assert capsys.readouterr().out.rstrip("\n") == expected
