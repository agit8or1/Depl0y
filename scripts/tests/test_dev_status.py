"""Tests for scripts/dev_status.py (standard library only).

    python3 -m unittest discover -s scripts/tests -p 'test_dev_status.py' -v
"""

import json
import os
import re
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import dev_status as ds  # noqa: E402


def roadmap():
    return json.loads((ROOT / ds.ROADMAP_JSON).read_text(encoding="utf-8"))


def item(**kw):
    base = {
        "id": "proxmox.example",
        "category": "proxmox",
        "title": "Example",
        "status": "planned",
        "evidence": ["none"],
        "note": "n",
    }
    base.update(kw)
    return base


def with_items(*items):
    data = roadmap()
    data["items"] = data["items"] + list(items)
    return data


class Validation(unittest.TestCase):
    def assertRejected(self, data, fragment):
        with self.assertRaises(ds.RoadmapError) as cm:
            ds.validate(data)
        self.assertIn(fragment, str(cm.exception))

    def test_repository_roadmap_is_valid(self):
        ds.validate(roadmap())

    def test_complete_needs_production_evidence(self):
        self.assertRejected(
            with_items(item(status="complete", evidence=["automated-tests"], verified="2026-01-01")),
            "complete requires 'production' evidence",
        )
        self.assertRejected(with_items(item(status="complete", evidence=["code"], verified="2026-01-01")), "production")
        self.assertRejected(with_items(item(status="complete", evidence=["demo"], verified="2026-01-01")), "production")

    def test_complete_needs_verified_date(self):
        self.assertRejected(with_items(item(status="complete", evidence=["production"])), "'verified' date")

    def test_verified_only_on_complete(self):
        self.assertRejected(
            with_items(item(status="awaiting_verification", evidence=["code"], verified="2026-01-01")),
            "only complete items",
        )

    def test_verified_not_in_future(self):
        data = with_items(item(status="complete", evidence=["production"], verified="2999-01-01"))
        self.assertRejected(data, "after asOf")

    def test_blocked_needs_blocker(self):
        self.assertRejected(with_items(item(status="blocked", evidence=["code"])), "blockedBy")
        self.assertRejected(with_items(item(blockedBy="x")), "only for blocked")

    def test_unknown_status_and_evidence(self):
        self.assertRejected(with_items(item(status="done")), "status must be one of")
        self.assertRejected(with_items(item(evidence=["vibes"])), "evidence must be")
        self.assertRejected(with_items(item(evidence=["none", "code"])), "cannot be combined")
        self.assertRejected(with_items(item(status="partial", evidence=["none"])), "needs some evidence")

    def test_ids(self):
        self.assertRejected(with_items(item(id="proxmox.endpoint-registration")), "duplicate id")
        self.assertRejected(with_items(item(id="guests.example")), "must start with its category")
        self.assertRejected(with_items(item(id="Bad Id")), "id must look like")
        self.assertRejected(with_items(item(category="nope", id="nope.x")), "unknown category")

    def test_note_and_fields(self):
        self.assertRejected(with_items(item(note="")), "note is required")
        self.assertRejected(with_items(item(percent=100)), "unknown fields")

    def test_docs_link_must_exist(self):
        self.assertRejected(with_items(item(docs="docs/NOPE.md")), "does not exist")

    def test_all_twelve_categories(self):
        data = roadmap()
        dropped = data["categories"].pop()
        data["items"] = [i for i in data["items"] if i["category"] != dropped["id"]]
        self.assertRejected(data, "expected 12")
        data = roadmap()
        cid = data["categories"][0]["id"]
        data["items"] = [i for i in data["items"] if i["category"] != cid]
        self.assertRejected(data, "has no items")


class Calculation(unittest.TestCase):
    def test_percent_rounds_down(self):
        self.assertEqual(ds.percent(2, 3), 66)
        self.assertEqual(ds.percent(199, 200), 99)  # never shows 100% before everything is done
        self.assertEqual(ds.percent(0, 0), 0)
        self.assertEqual(ds.percent(5, 5), 100)

    def test_only_complete_counts_and_deferred_is_excluded(self):
        data = roadmap()
        cat = data["categories"][0]["id"]
        data["items"] = [i for i in data["items"] if i["category"] != cat] + [
            item(id=f"{cat}.a", category=cat, status="complete", evidence=["production"], verified="2026-01-01"),
            item(id=f"{cat}.b", category=cat, status="awaiting_verification", evidence=["automated-tests"]),
            item(id=f"{cat}.c", category=cat, status="partial", evidence=["code"]),
            item(id=f"{cat}.d", category=cat, status="deferred"),
        ]
        stats = ds.calculate(data)
        c = stats["categories"][0]
        self.assertEqual((c["complete"], c["counted"], c["total"], c["percent"]), (1, 3, 4, 33))

    def test_overall_matches_items(self):
        data = roadmap()
        stats = ds.calculate(data)
        o = stats["overall"]
        self.assertEqual(o["total"], len(data["items"]))
        self.assertEqual(o["complete"], sum(1 for i in data["items"] if i["status"] == "complete"))
        self.assertEqual(sum(o["counts"].values()), o["total"])
        self.assertEqual(sum(c["complete"] for c in stats["categories"]), o["complete"])
        self.assertEqual(sum(c["counted"] for c in stats["categories"]), o["counted"])
        self.assertEqual(o["percent"], o["complete"] * 100 // o["counted"])

    def test_adding_unverified_items_never_raises_completion(self):
        before = ds.calculate(roadmap())["overall"]["percent"]
        after = ds.calculate(with_items(item(status="awaiting_verification", evidence=["code"])))["overall"]["percent"]
        self.assertLessEqual(after, before)


class Generated(unittest.TestCase):
    @unittest.skipIf(os.environ.get("DEV_STATUS_SKIP_CURRENT") == "1", "the workflow checks this with --check")
    def test_committed_files_are_current(self):
        for path, content in ds.build().items():
            self.assertEqual((ROOT / path).read_text(encoding="utf-8"), content, f"{path} is stale: run python3 scripts/dev_status.py")

    def test_output_is_deterministic(self):
        self.assertEqual(ds.build(), ds.build())

    def test_svgs_are_well_formed_and_accessible(self):
        files = ds.build()
        for p in (ds.OUT_SVG, ds.OUT_SVG_DARK):
            root = ET.fromstring(files[p])
            self.assertTrue(root.tag.endswith("svg"))
            self.assertEqual(root.get("role"), "img")
            title = root.find("{http://www.w3.org/2000/svg}title")
            self.assertIsNotNone(title)
            self.assertIn("% complete", title.text)
        self.assertIn('fill="#0d1117"', files[ds.OUT_SVG_DARK])
        self.assertIn('fill="#ffffff"', files[ds.OUT_SVG])

    def test_readme_block(self):
        readme = ds.build()[ds.README]
        self.assertEqual(readme.count(ds.START), 1)
        self.assertEqual(readme.count(ds.END), 1)
        block = readme[readme.index(ds.START): readme.index(ds.END)]
        stats = ds.calculate(roadmap())
        self.assertIn(f"**{stats['overall']['percent']}% complete**", block)
        self.assertIn('srcset="docs/dev-status-dark.svg"', block)
        self.assertIn('href="ROADMAP.md"', block)
        for c in stats["categories"]:
            self.assertIn(c["title"], block)
        for s in stats["statuses"]:
            self.assertIn(s["label"], block)
        # The block sits right after the badges and navigation, before the hero screenshot.
        self.assertLess(readme.index('href="docs/QUICKSTART.md">Quick start'), readme.index(ds.START))
        self.assertLess(readme.index(ds.END), readme.index("infrastructure-dashboard-dark.png"))

    def test_splice_requires_one_block(self):
        with self.assertRaises(ds.RoadmapError):
            ds.splice_readme("no markers", "x")
        with self.assertRaises(ds.RoadmapError):
            ds.splice_readme(f"{ds.START}{ds.END}{ds.START}{ds.END}", "x")

    def test_relative_links_resolve(self):
        files = ds.build()
        for path in (ds.README, ds.OUT_ROADMAP):
            text = files[path]
            for m in re.finditer(r'\]\(([^)\s]+)\)|(?:href|src|srcset)="([^"]+)"', text):
                target = (m.group(1) or m.group(2)).split("#")[0]
                if not target or target.startswith(("http://", "https://", "mailto:")):
                    continue
                self.assertTrue((ROOT / target).exists() or target in files, f"{path}: broken link {target}")

    def test_roadmap_anchors_resolve(self):
        text = ds.build()[ds.OUT_ROADMAP]
        anchors = {ds._anchor(h) for h in re.findall(r"^#{2,3} (.+)$", text, re.MULTILINE)}
        for a in re.findall(r"\]\(#([^)]+)\)", text):
            self.assertIn(a, anchors)


class Reconciliation(unittest.TestCase):
    known = {"proxmox.endpoint-registration", "bmc.ilo"}

    def check(self, msg, files, author="Someone"):
        return ds.check_commit(msg, author, files, self.known)

    def test_non_feature_commit_passes(self):
        self.assertIsNone(self.check("docs: fix typo", ["README.md", "docs/FEATURES.md"]))

    def test_feature_commit_without_reconciliation_fails(self):
        self.assertIn("without updating docs/roadmap.json", self.check("Add thing", ["backend/app/api/x.py"]))
        self.assertIsNotNone(self.check("Add thing", ["install.sh"]))
        self.assertIsNotNone(self.check("Add thing", ["frontend/src/views/X.vue"]))

    def test_roadmap_update_reconciles(self):
        self.assertIsNone(self.check("Add thing", ["backend/app/api/x.py", "docs/roadmap.json"]))

    def test_trailers(self):
        self.assertIsNone(self.check("Fix\n\nRoadmap: none", ["backend/app/x.py"]))
        self.assertIsNone(self.check("Fix\n\nRoadmap: bmc.ilo", ["backend/app/x.py"]))
        self.assertIsNone(self.check("Fix\n\nRoadmap: bmc.ilo, proxmox.endpoint-registration", ["backend/app/x.py"]))
        self.assertIn("unknown item", self.check("Fix\n\nRoadmap: bmc.nope", ["backend/app/x.py"]))

    def test_bots_are_exempt(self):
        self.assertIsNone(self.check("regen", ["backend/app/x.py"], author="github-actions[bot]"))
        self.assertIsNone(self.check("bump", ["frontend/src/x.js"], author="dependabot[bot]"))


if __name__ == "__main__":
    unittest.main()
