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
        "title": "Example feature",
        "scope": "current",
        "implementation": "complete",
        "validation": [],
        "readiness": "not_ready",
        "note": "n",
    }
    base.update(kw)
    return base


def with_items(*items):
    data = roadmap()
    data["items"] = data["items"] + list(items)
    return data


def only(cat_items, data=None):
    """The repository roadmap with the first category's items replaced."""
    data = data or roadmap()
    cat = data["categories"][0]["id"]
    data["items"] = [i for i in data["items"] if i["category"] != cat] + cat_items
    return data, cat


class Validation(unittest.TestCase):
    def assertRejected(self, data, fragment):
        with self.assertRaises(ds.RoadmapError) as cm:
            ds.validate(data)
        self.assertIn(fragment, str(cm.exception))

    def test_repository_roadmap_is_valid(self):
        ds.validate(roadmap())

    def test_untested_complete_feature_is_valid(self):
        # The methodology's core point: built but untested is still built.
        ds.validate(with_items(item()))

    def test_production_validation_needs_a_date(self):
        self.assertRejected(with_items(item(validation=["production"])), "requires a 'verified' date")
        self.assertRejected(with_items(item(validation=["automated"], verified="2026-01-01")), "only for items with production")
        self.assertRejected(with_items(item(validation=["production"], verified="2999-01-01")), "after asOf")

    def test_ready_needs_complete_production_and_no_blocker(self):
        self.assertRejected(with_items(item(readiness="ready", validation=["automated"])), "ready requires production")
        self.assertRejected(
            with_items(item(readiness="ready", implementation="substantial", validation=["production"], verified="2026-01-01")),
            "ready requires implementation 'complete'",
        )
        self.assertRejected(
            with_items(item(readiness="ready", validation=["production"], verified="2026-01-01", blockedBy="x")),
            "blocked feature cannot be ready",
        )

    def test_limited_needs_evidence_and_substance(self):
        self.assertRejected(with_items(item(readiness="limited")), "requires production validation")
        self.assertRejected(with_items(item(readiness="limited", validation=["automated"])), "requires production validation")
        self.assertRejected(with_items(item(readiness="limited", implementation="partial", validation=["automated"])),
                            "limited readiness requires")

    def test_not_started_has_no_evidence(self):
        self.assertRejected(with_items(item(implementation="not_started", validation=["automated"])), "cannot have test evidence")

    def test_enums(self):
        self.assertRejected(with_items(item(implementation="done")), "implementation must be one of")
        self.assertRejected(with_items(item(validation=["vibes"])), "validation must be")
        self.assertRejected(with_items(item(validation=["automated", "automated"])), "validation must be")
        self.assertRejected(with_items(item(readiness="yes")), "readiness must be one of")
        self.assertRejected(with_items(item(scope="someday")), "scope must be one of")

    def test_no_duplicate_counting(self):
        first = roadmap()["items"][0]
        self.assertRejected(with_items(item(id=first["id"], category=first["category"])), "duplicate id")
        self.assertRejected(with_items(item(title=first["title"].upper())), "duplicate title")

    def test_ids_fields_docs(self):
        self.assertRejected(with_items(item(id="guests.example")), "must start with its category")
        self.assertRejected(with_items(item(id="Bad Id")), "id must look like")
        self.assertRejected(with_items(item(category="nope", id="nope.x")), "unknown category")
        self.assertRejected(with_items(item(note="")), "note is required")
        self.assertRejected(with_items(item(percent=100)), "unknown fields")
        self.assertRejected(with_items(item(docs="docs/NOPE.md")), "does not exist")
        self.assertRejected(with_items(item(blockedBy="")), "must name the blocker")

    def test_categories(self):
        data = roadmap()
        dropped = data["categories"].pop()
        data["items"] = [i for i in data["items"] if i["category"] != dropped["id"]]
        self.assertRejected(data, "expected 12")
        data, cat = only([item(id="x.y", scope="future")])
        data["items"][-1]["id"] = f"{cat}.y"
        data["items"][-1]["category"] = cat
        self.assertRejected(data, "has no current-release items")


class Calculation(unittest.TestCase):
    def test_percent_rounds_down(self):
        self.assertEqual(ds.percent(200, 300), 66)
        self.assertEqual(ds.percent(19900, 20000), 99)
        self.assertEqual(ds.percent(0, 0), 0)

    def test_credits_follow_the_methodology(self):
        self.assertEqual({k: v[0] for k, v in ds.IMPLEMENTATION.items()},
                         {"complete": 100, "substantial": 75, "partial": 50, "early": 25, "not_started": 0})
        self.assertEqual({k: v[0] for k, v in ds.VALIDATION.items()},
                         {"production": 100, "automated": 50, "demo": 25, "none": 0})
        self.assertEqual({k: v[0] for k, v in ds.READINESS.items()}, {"ready": 100, "limited": 50, "not_ready": 0})

    def test_three_independent_indicators(self):
        cat = roadmap()["categories"][0]["id"]
        mk = lambda n, **kw: item(id=f"{cat}.{n}", category=cat, title=n, **kw)  # noqa: E731
        data, _ = only([
            mk("a", validation=["production", "automated"], verified="2026-01-01", readiness="ready"),
            mk("b"),                                                     # built, untested
            mk("c", implementation="substantial", validation=["production"], verified="2026-01-01", readiness="limited"),
            mk("d", implementation="partial", validation=["demo"]),
            mk("e", implementation="early"),
            mk("f", implementation="not_started"),
            mk("g", implementation="not_started", scope="future"),        # excluded everywhere
        ])
        c = ds.calculate(data)["categories"][0]
        self.assertEqual(c["items"], 6)
        self.assertEqual(c["development"]["points"], 100 + 100 + 75 + 50 + 25 + 0)
        self.assertEqual(c["development"]["percent"], 350 * 100 // 600)
        self.assertEqual(c["testing"]["points"], 100 + 0 + 100 + 25 + 0 + 0)
        self.assertEqual(c["readiness"]["points"], 100 + 0 + 50 + 0 + 0 + 0)
        self.assertEqual(c["development"]["counts"]["complete"], 2)
        self.assertEqual(c["testing"]["counts"], {"production": 2, "automated": 0, "demo": 1, "none": 3})

    def test_untested_feature_gets_full_development_credit(self):
        cat = roadmap()["categories"][0]["id"]
        data, _ = only([item(id=f"{cat}.a", category=cat)])
        c = ds.calculate(data)["categories"][0]
        self.assertEqual((c["development"]["percent"], c["testing"]["percent"], c["readiness"]["percent"]), (100, 0, 0))

    def test_future_items_never_lower_current_figures(self):
        before = ds.calculate(roadmap())["overall"]
        after = ds.calculate(with_items(item(implementation="not_started", scope="future", title="Some idea")))["overall"]
        for k in ("development", "testing", "readiness"):
            self.assertEqual(before[k]["percent"], after[k]["percent"])

    def test_overall_is_consistent(self):
        data = roadmap()
        stats = ds.calculate(data)
        o = stats["overall"]
        cur = [i for i in data["items"] if i["scope"] == "current"]
        self.assertEqual(o["items"], len(cur))
        self.assertEqual(stats["futureItems"], len(data["items"]) - len(cur))
        for k in ("development", "testing", "readiness"):
            self.assertEqual(sum(c[k]["points"] for c in stats["categories"]), o[k]["points"])
            self.assertEqual(sum(o[k]["counts"].values()), len(cur))
            self.assertEqual(o[k]["percent"], o[k]["points"] * 100 // o[k]["max"])
        L = stats["lists"]
        self.assertEqual(len(L["incomplete"]), len(cur) - o["development"]["counts"]["complete"])
        self.assertEqual(len(L["future"]), stats["futureItems"])


class Generated(unittest.TestCase):
    @unittest.skipIf(os.environ.get("DEV_STATUS_SKIP_CURRENT") == "1", "the workflow checks this with --check")
    def test_committed_files_are_current(self):
        for path, content in ds.build().items():
            self.assertEqual((ROOT / path).read_text(encoding="utf-8"), content, f"{path} is stale: run python3 scripts/dev_status.py")

    def test_output_is_deterministic(self):
        self.assertEqual(ds.build(), ds.build())

    def test_svgs_and_badges_are_well_formed(self):
        files = ds.build()
        o = ds.calculate(roadmap())["overall"]
        for p in (ds.OUT_SVG, ds.OUT_SVG_DARK, *ds.BADGES.values()):
            root = ET.fromstring(files[p])
            self.assertTrue(root.tag.endswith("svg"), p)
            self.assertIsNotNone(root.find("{http://www.w3.org/2000/svg}title"), p)
        for k, path in ds.BADGES.items():
            self.assertIn(f"{o[k]['percent']}%", files[path])
        for k in ("development", "testing", "readiness"):
            self.assertIn(f">{o[k]['percent']}%<", files[ds.OUT_SVG])
        self.assertIn('fill="#0d1117"', files[ds.OUT_SVG_DARK])

    def test_readme_block_shows_three_separate_indicators(self):
        readme = ds.build()[ds.README]
        self.assertEqual(readme.count(ds.START), 1)
        block = readme[readme.index(ds.START): readme.index(ds.END)]
        o = ds.calculate(roadmap())["overall"]
        for k, label, _f, _t in ds.INDICATORS:
            self.assertIn(f"**{label}**", block)
            self.assertIn(f"**{o[k]['percent']}%**", block)
            self.assertIn(ds.BADGES[k], block)
        self.assertIn('srcset="docs/dev-status-dark.svg"', block)
        self.assertIn('href="ROADMAP.md"', block)
        self.assertIn(ds.METHODOLOGY, block)
        self.assertLess(readme.index('href="docs/QUICKSTART.md">Quick start'), readme.index(ds.START))
        self.assertLess(readme.index(ds.END), readme.index("infrastructure-dashboard-dark.png"))

    def test_splice_requires_one_block(self):
        with self.assertRaises(ds.RoadmapError):
            ds.splice_readme("no markers", "x")
        with self.assertRaises(ds.RoadmapError):
            ds.splice_readme(f"{ds.START}{ds.END}{ds.START}{ds.END}", "x")

    def test_relative_links_resolve(self):
        files = ds.build()
        for path in (ds.README, ds.OUT_ROADMAP, ds.METHODOLOGY):
            text = files.get(path) or (ROOT / path).read_text(encoding="utf-8")
            base = (ROOT / path).parent
            for m in re.finditer(r'\]\(([^)\s]+)\)|(?:href|src|srcset)="([^"]+)"', text):
                target = (m.group(1) or m.group(2)).split("#")[0]
                if not target or target.startswith(("http://", "https://", "mailto:")):
                    continue
                resolved = (base / target).resolve()
                rel = os.path.relpath(resolved, ROOT)
                self.assertTrue(resolved.exists() or rel in files, f"{path}: broken link {target}")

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

    def test_squash_merge_combines_none_with_item_ids(self):
        # GitHub's squash message lists every commit's trailer (e.g. PR #77).
        msg = "Hardening (#77)\n\n* a\n\nRoadmap: bmc.ilo\n\n* b\n\nRoadmap: none\n"
        self.assertIsNone(self.check(msg, ["backend/app/x.py"]))
        self.assertIn("unknown item(s): bmc.nope",
                      self.check(msg.replace("bmc.ilo", "bmc.nope"), ["backend/app/x.py"]))

    def test_tooling_trailers_are_checked_before_squashing(self):
        tooling = ["frontend/package-lock.json"]
        bad = "Fix dependency\n\nRoadmap: none - frontend tooling security update"
        self.assertIn("unknown item", self.check(bad, tooling))
        self.assertIn("unknown item", self.check(bad, tooling + ["backend/app/core/config.py"]))
        self.assertIsNone(self.check("Fix dependency", tooling))
        self.assertIsNone(self.check("Fix dependency\n\nRoadmap: none", tooling))

    def test_empty_trailer_cannot_reconcile_a_change(self):
        for value in ("", " ", ",", "bmc.ilo,", "none,,bmc.ilo", "\nnone"):
            with self.subTest(value=value):
                self.assertIsNotNone(self.check("Fix\n\nRoadmap: " + value, ["backend/app/x.py"]))

    def test_bots_are_exempt(self):
        self.assertIsNone(self.check("regen", ["backend/app/x.py"], author="github-actions[bot]"))
        self.assertIsNone(self.check("bump", ["frontend/src/x.js"], author="dependabot[bot]"))


if __name__ == "__main__":
    unittest.main()
