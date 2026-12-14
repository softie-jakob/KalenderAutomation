import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

from src.dienstplan import (
    _fold,
    build_ics,
    compare_people,
    parse_legend,
    parse_plan,
    publish_output,
    process_once,
    select_latest_plan,
)


TEXT = """Dienstplan: 020RKT Von: 01.10.2026 Bis: 03.10.2026 Version: 02
01 02 03
Gruber J. . 07B SEF 185:15
Kollege T. . 07T . 185:15
06B   Tour 6 - BF - 06:00-18:00   07B   Tour 7 - BF - 06:30-18:00   SEF   SEF Ausbildung - 8h
"""


class DienstplanTests(unittest.TestCase):
    def test_legend_extracts_times(self) -> None:
        legend = parse_legend(["07B   Tour 7 - BF - 06:30-18:00   SEF   SEF Ausbildung - 8h"])
        self.assertEqual(legend["07B"].start.hour, 6)
        self.assertEqual(legend["07B"].end.hour, 18)
        self.assertFalse(legend["SEF"].is_timed)

    def test_fd_is_a_timed_reserve_shift(self) -> None:
        definition = parse_legend(["FD   Fahrdienstreserve"])["FD"]

        self.assertEqual(definition.description, "Fahrdienstreserve")
        self.assertEqual(definition.start.hour, 7)
        self.assertEqual(definition.start.minute, 0)
        self.assertEqual(definition.end.hour, 18)
        self.assertEqual(definition.end.minute, 0)

    def test_hof_tour_times_depend_on_tour_code(self) -> None:
        legend = parse_legend([(
            "FD Fahrdienst  (Reserve) GM Garagenmeister 06:00-16:00 "
            "GMT Garagenmeister ZD H1B Dst Hof Beifahrer 2 "
            "H1F Dst Hof Fahrer 2 H1T Dst Hof Transportführer 2 "
            "HOF Dst Hof Fahrer HOT Dst Hof Transportführer"
        )])

        for code in ("HOF", "HOT"):
            with self.subTest(code=code):
                self.assertEqual(legend[code].start.hour, 7)
                self.assertEqual(legend[code].end.hour, 19)
        for code in ("H1B", "H1F", "H1T"):
            with self.subTest(code=code):
                self.assertEqual(legend[code].start.hour, 6)
                self.assertEqual(legend[code].end.hour, 18)

    def test_known_codes_are_recognized_in_pdf_legend_layout(self) -> None:
        legend = parse_legend([
            "06B Tour 6 - BF - 06:00-18:00",
            "FD Fahrdienst (Reserve) GM Garagenmeister 06:00-16:00",
            "U Urlaub X Wunschfrei",
        ])

        self.assertEqual(legend["U"].description, "Urlaub")
        self.assertEqual(legend["X"].description, "Wunschfrei")
        self.assertEqual(legend["XR"].description, "Wunschfrei")
        self.assertEqual(legend["FD"].start.hour, 7)
        self.assertEqual(legend["FD"].end.hour, 18)

    def test_parse_and_stable_uid(self) -> None:
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.txt"
            path.write_text(TEXT, encoding="utf-8")
            plan = parse_plan(path)
            ics = build_ics(plan, datetime(2026, 10, 1, tzinfo=timezone.utc))
        self.assertEqual(len(plan.shifts), 2)
        self.assertIn("UID:gruber-j-20261002@kalender-automation.local", ics)
        unfolded_ics = ics.replace("\r\n ", "")
        self.assertIn("Besatzungsmitglieder: Kol", unfolded_ics)
        self.assertIn("lege T. (07T Rolle T)", unfolded_ics)
        self.assertIn("DTSTART;VALUE=DATE:20261003", ics)
        self.assertNotIn("UID:gruber-j-20261001", ics)

    def test_parse_legend_starting_at_first_tour(self) -> None:
        from pathlib import Path
        import tempfile

        text = TEXT.replace(
            "Gruber J. . 07B SEF",
            "Gruber J. 01B 07B SEF",
        ).replace(
            "06B   Tour 6 - BF - 06:00-18:00",
            "01B   Tour 1 - BF - 06:00-17:00   06B   Tour 6 - BF - 06:00-18:00",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.txt"
            path.write_text(text, encoding="utf-8")
            plan = parse_plan(path)

        self.assertEqual(plan.shifts[0].definition.code, "01B")
        self.assertEqual(plan.shifts[0].definition.start.hour, 6)
        self.assertEqual(plan.shifts[0].definition.end.hour, 17)
        self.assertFalse(any("01B" in warning for warning in plan.warnings))

    def test_ics_folding_keeps_every_line_within_75_octets(self) -> None:
        folded = _fold("X:" + "ä" * 80)

        self.assertTrue(all(len(line.encode("utf-8")) <= 75 for line in folded.split("\r\n")))

    def test_vacation_and_requested_days_off_are_all_day_events(self) -> None:
        from pathlib import Path
        import tempfile

        text = TEXT.replace(
            "Gruber J. . 07B SEF",
            "Gruber J. U X XR",
        ).replace(
            "06B   Tour 6 - BF - 06:00-18:00   07B   Tour 7 - BF - 06:30-18:00   SEF   SEF Ausbildung - 8h",
            "06B   Tour 6 - BF - 06:00-18:00   U   Urlaub   X   Wunschfrei   XR   Wunschfrei (Reserve)",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.txt"
            path.write_text(text, encoding="utf-8")
            plan = parse_plan(path)
            ics = build_ics(plan)

        self.assertEqual(len(plan.shifts), 3)
        self.assertIn("SUMMARY:U - Urlaub", ics)
        self.assertIn("SUMMARY:X - Wunschfrei", ics)
        self.assertIn("SUMMARY:XR - Wunschfrei", ics)
        self.assertIn("DTSTART;VALUE=DATE:20261001", ics)
        self.assertIn("DTSTART;VALUE=DATE:20261002", ics)
        self.assertIn("DTSTART;VALUE=DATE:20261003", ics)

    def test_crew_matches_first_two_characters_and_reports_role(self) -> None:
        from pathlib import Path
        import tempfile

        text = TEXT.replace("07B SEF", "B1B SEF").replace("07T .", "B1T .")
        text = text.replace("07B   Tour 7", "B1B   Tour B1").replace(
            "SEF   SEF", "B1T   Tour B1 - TF - 06:30-18:00   SEF   SEF"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.txt"
            path.write_text(text, encoding="utf-8")
            plan = parse_plan(path)
            ics = build_ics(plan)

        self.assertIn("Kollege T. (B1T Rolle T)", ics.replace("\r\n ", ""))

    def test_crew_matching_supports_long_tour_codes_and_ignores_special_codes(self) -> None:
        from pathlib import Path
        import tempfile

        text = TEXT.replace("07B SEF", "R12B SEF").replace("07T .", "R12T .")
        text = text.replace("07B   Tour 7", "R12B   Tour R12").replace(
            "SEF   SEF", "R12T   Tour R12 - TF - 06:30-18:00   SEF   SEF"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.txt"
            path.write_text(text, encoding="utf-8")
            plan = parse_plan(path)

        self.assertEqual(
            plan.shifts[0].crew_members,
            ("Kollege T. (R12T Rolle T)",),
        )

        self.assertNotIn(
            "SEF Rolle",
            build_ics(plan).replace("\r\n ", ""),
        )

    def test_pdf_rows_keep_first_code_after_name_marker(self) -> None:
        from pathlib import Path
        import tempfile

        text = """Dienstplan: 020RKT Von: 01.10.2026 Bis: 03.10.2026 Version: 02
01 02 03
Gruber J. .
07B
.
100:00
Kollege T. .
07T
.
.
Kollege T. 100:00
06B   Tour 6 - BF - 06:00-18:00   07B   Tour 7 - BF - 06:30-18:00
07T   Tour 7 - TF - 06:30-18:00
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.txt"
            path.write_text(text, encoding="utf-8")
            plan = parse_plan(path)

        self.assertEqual(plan.shifts[0].crew_members, ("Kollege T. (07T Rolle T)",))

    def test_pdf_row_accepts_category_suffix_after_person_name(self) -> None:
        from pathlib import Path
        import tempfile

        text = """Dienstplan: 020RKT Von: 01.11.2026 Bis: 03.11.2026 Version: 03
01 02 03
Müller K. E
R12B
.
.
Müller K. 100:00
R12B   Tour R12 - BF - 06:30-18:00
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.txt"
            path.write_text(text, encoding="utf-8")
            plan = parse_plan(path, target_person="Müller K.")

        self.assertEqual(plan.shifts[0].definition.code, "R12B")

    def test_pdf_row_keeps_first_multiletter_shift_code_after_person_name(self) -> None:
        from pathlib import Path
        import tempfile

        text = """Dienstplan: 020RKT Von: 01.01.2027 Bis: 03.01.2027 Version: 01
01 02 03
Gruber J. XR
07B
.
100:00
06B   Tour 6 - BF - 06:00-18:00   07B   Tour 7 - BF - 06:30-18:00
XR   Wunschfrei
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.txt"
            path.write_text(text, encoding="utf-8")
            plan = parse_plan(path)

        self.assertEqual(plan.shifts[0].day, date(2027, 1, 1))
        self.assertEqual(plan.shifts[0].definition.code, "XR")

    def test_process_saves_extracted_text_and_ics(self) -> None:
        from pathlib import Path
        import tempfile

        from src.dienstplan import process_once

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("input", "working", "output"):
                (root / name).mkdir()
            (root / "input" / "plan.txt").write_text(TEXT, encoding="utf-8")

            process_once(root)

            self.assertEqual(
                (root / "working" / "plan.txt").read_text(encoding="utf-8"),
                TEXT,
            )
            self.assertTrue((root / "output" / "dienstplan-gruber-j.ics").exists())

    def test_json_config_creates_one_calendar_per_person(self) -> None:
        from pathlib import Path
        import tempfile

        text = TEXT.replace(
            "Kollege T. . 07T .",
            "Kollege T. . 07T 07B",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("input", "working", "output"):
                (root / name).mkdir()
            (root / "input" / "2610 V1.txt").write_text(text, encoding="utf-8")
            (root / "input" / "personen.json").write_text(
                '{"personen": ["Gruber J.", "Kollege T."]}', encoding="utf-8"
            )

            process_once(root)

            self.assertTrue((root / "output" / "dienstplan-gruber-j.ics").exists())
            self.assertTrue((root / "output" / "dienstplan-kollege-t.ics").exists())
            self.assertIn(
                "X-WR-CALNAME:Dienstplan Kollege T.",
                (root / "output" / "dienstplan-kollege-t.ics").read_text(encoding="utf-8"),
            )

    def test_json_config_reports_unknown_person(self) -> None:
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "input").mkdir()
            (root / "input" / "plan.txt").write_text(TEXT, encoding="utf-8")
            (root / "input" / "personen.json").write_text(
                '{"personen": ["Nicht vorhanden"]}', encoding="utf-8"
            )

            with self.assertRaisesRegex(ValueError, "Person 'Nicht vorhanden' wurde nicht gefunden"):
                process_once(root)

    def test_multiple_months_use_filename_versions_and_are_merged(self) -> None:
        from pathlib import Path
        import tempfile
        from src.dienstplan import process_once

        october = TEXT.replace("01.10.2026 Bis: 03.10.2026", "01.10.2026 Bis: 03.10.2026")
        november = TEXT.replace("01.10.2026 Bis: 03.10.2026", "01.11.2026 Bis: 03.11.2026")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("input", "working", "output"):
                (root / name).mkdir()
            (root / "input" / "2610 V1.txt").write_text(october, encoding="utf-8")
            (root / "input" / "2611 V1.txt").write_text(november, encoding="utf-8")
            process_once(root)
            ics = (root / "output" / "dienstplan-gruber-j.ics").read_text(encoding="utf-8")

        self.assertIn("DTSTART;TZID=Europe/Vienna:20261002T063000", ics)
        self.assertIn("DTSTART;TZID=Europe/Vienna:20261102T063000", ics)

    def test_same_version_uses_only_the_newest_file(self) -> None:
        from pathlib import Path
        import tempfile
        import os

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "input").mkdir()
            older = root / "input" / "older.txt"
            newer = root / "input" / "newer.txt"
            older.write_text(TEXT.replace("Version: 02", "Version: 01"), encoding="utf-8")
            newer.write_text(
                TEXT.replace("Version: 02", "Version: 01").replace("07B SEF", "07T SEF"),
                encoding="utf-8",
            )
            os.utime(older, (100, 100))
            os.utime(newer, (200, 200))

            _, _, plan, _ = select_latest_plan(root / "input")

        self.assertEqual(plan.shifts[0].definition.code, "07T")

    def test_publish_commits_only_the_calendar_file(self) -> None:
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = root / "pages"
            (root / "output").mkdir()
            pages.mkdir()
            source = root / "output" / "dienstplan-gruber-j.ics"
            source.write_text("calendar", encoding="utf-8")

            with patch("src.dienstplan.subprocess.run") as run:
                run.return_value.returncode = 1
                publish_output(root, pages, "Gruber J.")

        commit_call = run.call_args_list[2]
        self.assertIn("--only", commit_call.args[0])
        self.assertEqual(commit_call.args[0][-1], "dienstplan-gruber-j.ics")

    def test_change_report_backup_archive_dry_run_and_person(self) -> None:
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("input", "working", "output"):
                (root / name).mkdir()
            old_source = root / "input" / "2610 V1.txt"
            source = root / "input" / "2610 V2.txt"
            old_source.write_text(TEXT, encoding="utf-8")
            source.write_text(TEXT, encoding="utf-8")

            process_once(root, target_person="Gruber J.")
            source.write_text(TEXT.replace("07B SEF", "07T SEF"), encoding="utf-8")
            process_once(root, target_person="Gruber J.")

            self.assertTrue(list((root / "working" / "history").glob("*.ics")))
            self.assertTrue(list((root / "working" / "archive").glob("*-2610 V1.txt")))
            self.assertFalse(old_source.exists())
            self.assertIn("GEÄNDERT", (root / "working" / "changes.txt").read_text(encoding="utf-8"))
            before = (root / "output" / "dienstplan-gruber-j.ics").read_bytes()
            process_once(root, target_person="Gruber J.", dry_run=True)
            self.assertEqual(before, (root / "output" / "dienstplan-gruber-j.ics").read_bytes())
            self.assertIn("X-WR-CALNAME:Dienstplan Andere P.", build_ics(parse_plan(source), target_person="Andere P."))

    def test_compare_people_writes_markdown(self) -> None:
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "input").mkdir()
            text = TEXT.replace("Gruber J. . 07B SEF", "Gruber J. . 07B SEF")
            (root / "input" / "2610 V1.txt").write_text(text, encoding="utf-8")
            target = compare_people(root, "Gruber J.", "Kollege T.")
            markdown = target.read_text(encoding="utf-8")

        self.assertIn("# Dienstplanvergleich: Gruber J. und Kollege T.", markdown)
        self.assertIn("| 02.10.2026 | 07B (06:30–18:00) | 07T (ganztägig) | Unterschiedlich |", markdown)


if __name__ == "__main__":
    unittest.main()
