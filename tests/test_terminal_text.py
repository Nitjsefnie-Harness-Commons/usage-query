"""Control characters from responses and caches reach the terminal escaped; --json keeps them raw."""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import _util
from test_claude_accounts import Response
from test_usage_query_behavior import _zai_sources

SEQUENCE, ESCAPED = "\x1b]0;T\x07\x1b[2J\u202e", "\\x1b]0;T\\x07\\x1b[2J\\u202e"


def _load():
    return _util.load(_util.script("query.py"), "usage_query_terminal_text")


def _main(mod, *flags):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = mod.main(list(flags))
    return rc, out.getvalue(), err.getvalue()


def test_escape_shows_control_bidi_and_separator_characters_as_escapes_and_keeps_other_text(tmp):
    del tmp
    text = _load().terminal_text
    assert Path(text.__file__).samefile(_util.script("terminal_text.py")), "not this checkout's terminal_text"
    assert text.escape("a\x00\t\n\r\x1b\x1f\x7f\x80\x9b\x9fb") == "a\\x00\\t\\n\\r\\x1b\\x1f\\x7f\\x80\\x9b\\x9fb"
    assert text.escape(invisible := "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f\u2028\u2029\u061c") == "".join(f"\\u{ord(char):04x}" for char in invisible)
    assert text.escape(kept := " ~\xa0é z.ai — 当前用户 ✓\\x1b\u200d\u2010\u2027\u202f") == kept


def test_a_zai_error_message_reaches_stderr_escaped_and_json_raw(tmp):
    del tmp
    mod = _load()
    key = Path(mod.ZAI_KEY_FILES[0])
    key.parent.mkdir(parents=True)
    key.write_text("k" * 49 + "\n", encoding="utf-8")
    error = "RuntimeError: z.ai quota API error: "
    with _zai_sources(mod, files=(str(key),)), mock.patch(_util.URLOPEN, side_effect=lambda *_a, **_k: Response({"code": 500, "msg": SEQUENCE})) as opened:
        rc, out, err = _main(mod, "--zai")
        assert (rc, out, err) == (1, "", f"z.ai: ERROR — {error}{ESCAPED}\n"), (rc, out, err)
        rc, raw, err = _main(mod, "--zai", "--json")
    got = json.loads(raw)
    assert rc == 1 and err == "" and opened.call_count == 2 and raw == json.dumps(got, indent=2) + "\n" and got["errors"] == {"zai": error + SEQUENCE}, (rc, err, raw, opened.call_args_list)


def test_every_error_line_reaches_stderr_escaped(tmp):
    del tmp
    mod = _load()

    def accounts(_live, errors):
        errors["claude:b" + SEQUENCE] = SEQUENCE
        raise RuntimeError(SEQUENCE)
    failing = mock.Mock(side_effect=RuntimeError(SEQUENCE))
    with mock.patch.multiple(mod, query_claude=failing, query_claude_accounts=accounts, query_openrouter=failing):
        rc, out, err = _main(mod, "--claude")
    assert (rc, out) == (1, "") and err.splitlines() == [f"Claude: ERROR — RuntimeError: {ESCAPED}", f"Claude b{ESCAPED}: ERROR — {ESCAPED}", f"OpenRouter: ERROR — RuntimeError: {ESCAPED}", f"Claude accounts: ERROR — RuntimeError: {ESCAPED}"], err


def test_a_reading_renders_its_labels_errors_and_notes_escaped_and_json_raw(tmp):
    del tmp
    mod = _load()
    window = {"pct": 1, "pace_pct": None, "recover_in": None, "resets_at": "r", "resets_in": "1h"}
    reading = {"five_hour": window, "_scoped": [dict(window, label="7d:" + SEQUENCE)], "_stale_age": 5, "_stale_error": "E: " + SEQUENCE}
    with mock.patch.object(mod, "query_codex", return_value=reading):
        rc, text, err = _main(mod, "--codex")
        assert json.loads(_main(mod, "--codex", "--json")[1])["usage"]["codex"] == reading
    assert rc == 0 and err == "" and text.splitlines()[:3] == ["account                                                          window                        used  max*  resets  in", f"Codex (cached 5s; refresh failed: E: {ESCAPED})  5h                              1%     —  r       1h", f"{' ' * 65}7d:{ESCAPED}    1%     —  r       1h"], text
    assert mod._render_table([], ["note " + SEQUENCE]).splitlines()[2] == "note " + ESCAPED


if __name__ == "__main__":
    raise SystemExit(_util.runner(_util.collect(globals()), "usagequeryterminaltext_"))
