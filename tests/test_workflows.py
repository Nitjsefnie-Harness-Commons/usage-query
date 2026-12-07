import re
import sys
from pathlib import Path

import _util


def test_codeql_analyses_the_python_code_and_the_workflow_files(tmp):
    text = (Path(_util.SCRIPTS).parent / ".github" / "workflows" / "codeql.yml").read_text(encoding="utf-8")
    assert (languages := sorted(re.findall(r"^ *- language: (\S+)$", text, re.M))) == ["actions", "python"], languages
    assert "languages: ${{ matrix.language }}" in text and "queries: security-extended" in text


if __name__ == "__main__":
    sys.exit(_util.runner(_util.collect(globals()), "workflows_"))
