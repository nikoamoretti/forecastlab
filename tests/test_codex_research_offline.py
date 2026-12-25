import tempfile
import unittest
from pathlib import Path

from forecastlab.cursor_research import codex_agent


class CodexOfflineInvocationTest(unittest.TestCase):
    def test_stub_writes_final_message_to_output_file(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder) / "codex"
            fake.write_text(
                "#!/bin/sh\n"
                "out=''\n"
                "prev=''\n"
                "for arg in \"$@\"; do\n"
                "  if [ \"$prev\" = '-o' ]; then out=\"$arg\"; fi\n"
                "  prev=\"$arg\"\n"
                "done\n"
                "printf '%s' '{\"sources\":[],\"facts\":[]}' > \"$out\"\n"
            )
            fake.chmod(0o755)
            reply = codex_agent("offline-test-model", 5, str(fake))("offline test")
            self.assertEqual(reply, '{"sources":[],"facts":[]}')


if __name__ == "__main__":
    unittest.main()


def test_codex_rejects_mixed_provider_evidence(tmp_path: Path) -> None:
    import json

    import pytest

    from forecastlab.cursor_research import research

    for provider in ("cursor", "codex"):
        (tmp_path / "research.json").write_text(json.dumps({
            "provider": provider, "findings": {"q": {}}, "researched_by": {"q": "other-model"},
        }))
        with pytest.raises(ValueError, match="Isolate"):
            research(tmp_path, lambda _: "", "2026-01-01", parallel=1, budget=1, provider="codex")
