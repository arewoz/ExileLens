"""Offline contract tests for the Discord release announcement payload."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("discord_release_announcement", ROOT / "scripts" / "discord_release_announcement.py")
assert SPEC and SPEC.loader
announcement = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(announcement)


def _fields(payload: dict[str, object]) -> dict[str, str]:
    return {field["name"]: field["value"] for field in payload["embeds"][0]["fields"]}


def test_one_highlight_has_a_complete_release_layout(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.txt"
    changelog.write_text("0.2.1b3\n-------\n- One real change.\n", encoding="utf-8")
    payload = announcement.build_payload("v0.2.1b3", changelog)
    embed = payload["embeds"][0]
    fields = _fields(payload)
    assert embed["title"] == "ExileLens 0.2.1b3"
    assert embed["description"] == "A new ExileLens beta is out."
    assert fields["What's new"] == "• One real change."
    assert fields["Download"].endswith("/releases/tag/v0.2.1b3)")
    assert announcement.CHANGELOG_URL in fields["Full changelog"]
    assert embed["footer"]["text"] == "ExileLens · Free & Open Source"


def test_highlights_are_bounded_ordered_and_mentions_are_neutralized(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.txt"
    bullets = "".join(f"- item {n}\n" for n in range(5, 11))
    changelog.write_text(
        "1.2.3\n-----\n- @everyone first\n- @here second\n- <@123> third\n- <@&123> fourth\n" + bullets + "\n1.2.2\n-----\n- old\n",
        encoding="utf-8",
    )
    fields = _fields(announcement.build_payload("1.2.3", changelog))
    highlights = fields["What's new"].splitlines()
    assert len(highlights) == announcement.MAX_HIGHLIGHTS == 8
    assert "first" in highlights[0] and "fourth" in highlights[3] and "item 8" in highlights[7]
    assert "old" not in fields["What's new"]
    assert all(token not in fields["What's new"] for token in ("@everyone", "@here", "<@123>", "<@&123>"))


def test_bold_titles_become_headlines_and_long_text_is_cut_on_a_word(tmp_path: Path) -> None:
    long_fix = "**Fix:** " + "trade searches never fall back to the Standard league " * 5
    changelog = tmp_path / "CHANGELOG.txt"
    changelog.write_text(
        "2.0.0\n-----\n- **Sync with PoB2:** Overview reloads your build.\n- **Works with newer PoB** (after 0.23.1).\n"
        f"- {long_fix}\n",
        encoding="utf-8",
    )
    highlights = _fields(announcement.build_payload("2.0.0", changelog))["What's new"].splitlines()
    assert highlights[:2] == ["• **Sync with PoB2**", "• **Works with newer PoB**"]
    fix = highlights[2]
    assert fix.endswith("…") and len(fix) <= 2 + 160
    assert fix[:-1].rstrip().split()[-1] in long_fix.split()  # cut between words, never inside one


def test_the_field_stays_within_discords_limit(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.txt"
    changelog.write_text("3.0.0\n-----\n" + "".join(f"- {'word ' * 60}{n}\n" for n in range(8)), encoding="utf-8")
    value = _fields(announcement.build_payload("3.0.0", changelog))["What's new"]
    assert len(value) <= 1024


def test_the_1_1_0_announcement_names_poe2_1_0_readiness() -> None:
    value = _fields(announcement.build_payload("1.1.0", ROOT / "packaging" / "CHANGELOG.txt"))["What's new"]
    assert "**Ready for Path of Exile 2 1.0**" in value


def test_no_highlights_has_a_useful_neutral_fallback(tmp_path: Path) -> None:
    payload = announcement.build_payload("1.2.3", tmp_path / "missing.txt")
    fields = _fields(payload)
    assert fields["What's new"] == "See the full changelog for release details."
    assert "/releases/tag/v1.2.3" in fields["Download"]
    assert announcement.CHANGELOG_URL in fields["Full changelog"]


def test_payload_uses_only_safe_github_links_and_disables_mentions() -> None:
    payload = announcement.build_payload("0.2.1b3", ROOT / "packaging" / "CHANGELOG.txt")
    assert payload["allowed_mentions"] == {"parse": []}
    for value in _fields(payload).values():
        for url in re.findall(r"https://[^)]+", value):
            assert url.startswith(announcement.REPOSITORY_URL + "/")


def test_workflow_posts_after_release_and_treats_discord_as_best_effort() -> None:
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert workflow.index("Create published release") < workflow.index("Announce published release on Discord")
    assert "${{ secrets.DISCORD_RELEASE_WEBHOOK }}" in workflow
    assert "DISCORD_RELEASE_WEBHOOK is not configured" in workflow
    assert "catch {" in workflow
    assert "the release remains published" in workflow


def test_stable_release_is_announced_as_a_release_not_a_beta(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.txt"
    changelog.write_text("1.0.0\n-----\n- One real change.\n", encoding="utf-8")
    embed = announcement.build_payload("v1.0.0", changelog)["embeds"][0]
    assert embed["title"] == "ExileLens 1.0.0"
    assert embed["description"] == "ExileLens 1.0.0 is out."
    assert "beta" not in (embed["title"] + embed["description"]).lower()


def test_release_title_and_name_in_the_workflow_follow_the_version() -> None:
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert workflow.splitlines()[0] == "name: Windows release"
    assert "--title $releaseTitle" in workflow
    assert "-match 'b\\d+$'" in workflow
    assert '"ExileLens $env:RELEASE_VERSION - Beta" } else { "ExileLens $env:RELEASE_VERSION" }' in workflow
    assert '--title "ExileLens $env:RELEASE_VERSION - Beta"' not in workflow
