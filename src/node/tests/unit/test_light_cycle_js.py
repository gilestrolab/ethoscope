"""
The light-cycle arithmetic behind the incubators page (static/js/controllers/lightCycle.js).

The page decides in the browser whether an incubator's lights are on, how long
until they change, and how a cycle that is not 24 h long falls on the clock.
The node (``incubators.schedule.is_light_on``), the ethoscope's light daemon and
the incubator firmware make the on/off decision themselves, so the browser's
copy is a fourth implementation and is only right if it agrees with them. The
tests here hold it to the node's function over a grid of schedules and moments,
then check what only the page computes: the countdown, the rewrite of older
records so that ZT0 is lights-on, the form's validation, and the geometry of
the picture.

There is no JS test runner in this repo, so the file is driven through node.
"""

import datetime
import itertools
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ethoscope_node.incubators import schedule

LIGHT_CYCLE_JS = (
    Path(__file__).resolve().parents[2]
    / "static"
    / "js"
    / "controllers"
    / "lightCycle.js"
)

# Reads {fn, args} calls from stdin, answers with the list of results.
HARNESS = """
const L = require(%(module)s);
const calls = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = calls.map(c => {
  const r = L[c.fn].apply(null, c.args);
  return r === undefined ? null : r;
});
process.stdout.write(JSON.stringify(out));
"""

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

DAY = 86400
# 2026-12-13 09:00 UTC and 2026-12-15 16:20 UTC
ANCHOR = datetime.datetime(2026, 12, 13, 9, 0, tzinfo=datetime.UTC).timestamp()
NOW = datetime.datetime(2026, 12, 15, 16, 20, tzinfo=datetime.UTC).timestamp()


def run_js(calls):
    """Run ``[(fn, [args...]), ...]`` in lightCycle.js and return the results."""
    payload = json.dumps([{"fn": fn, "args": args} for fn, args in calls])
    completed = subprocess.run(
        ["node", "-e", HARNESS % {"module": json.dumps(str(LIGHT_CYCLE_JS))}],
        input=payload,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def js(fn, *args):
    return run_js([(fn, list(args))])[0]


def node_says_on(period, anchor, on, off, ts):
    """The node's decision at unix time ``ts``, with the clock read as UTC."""
    if anchor is None:
        utc = datetime.datetime.fromtimestamp(ts, datetime.UTC)
        now = utc.time().replace(tzinfo=None)
    else:
        now = float(ts)
    return schedule.is_light_on(on, off, now=now, period_minutes=period, anchor=anchor)


# (period minutes, anchor, lights_on, lights_off)
SCHEDULES = [
    (1440, None, "09:00", "21:00"),  # the usual day
    (1440, None, "22:00", "06:00"),  # across midnight
    (1440, None, "00:00", "12:00"),
    (1440, None, "07:30", "07:45"),
    (1440, ANCHOR, "00:00", "12:00"),  # 24 h, but phased by an anchor
    (1680, ANCHOR, "00:00", "14:00"),  # 28 h as the form writes it
    (1260, ANCHOR, "09:00", "18:00"),  # 21 h, older record with an offset
    (1260, ANCHOR, "18:00", "02:00"),  # light phase across the end of the cycle
    (1350, ANCHOR, "00:00", "11:15"),  # 22.5 h
    (2880, ANCHOR, "00:00", "23:45"),  # 48 h
    (1680, NOW + 5 * DAY, "00:00", "14:00"),  # anchor still in the future
]

# Moments around the anchor and around now, on and off the minute.
MOMENTS = [
    base + hours * 3600 + seconds
    for base in (ANCHOR, NOW)
    for hours in (-50, -27.5, -9, -1, 0, 0.25, 3, 9, 11.25, 12, 14, 21, 23.75, 28, 61)
    for seconds in (0, 1, 59)
]


class TestStatusAgreesWithTheNode:
    def test_on_off_matches_is_light_on(self):
        cases = list(itertools.product(SCHEDULES, MOMENTS))
        results = run_js(
            [
                ("status", [period, anchor, on, off, ts * 1000])
                for (period, anchor, on, off), ts in cases
            ]
        )
        for ((period, anchor, on, off), ts), result in zip(cases, results, strict=True):
            assert result is not None
            assert result["on"] is node_says_on(period, anchor, on, off, ts), (
                period,
                anchor,
                on,
                off,
                datetime.datetime.fromtimestamp(ts, datetime.UTC).isoformat(),
            )

    def test_countdown_ends_exactly_at_the_next_transition(self):
        """The state holds until one second before the countdown runs out, then flips."""
        cases = list(itertools.product(SCHEDULES, MOMENTS))
        results = run_js(
            [
                ("status", [period, anchor, on, off, ts * 1000])
                for (period, anchor, on, off), ts in cases
            ]
        )
        for ((period, anchor, on, off), ts), result in zip(cases, results, strict=True):
            wait = result["msToNext"] / 1000
            assert 0 < wait <= period * 60
            just_before = node_says_on(period, anchor, on, off, ts + wait - 1)
            at_transition = node_says_on(period, anchor, on, off, ts + wait)
            assert just_before is result["on"], (period, anchor, on, off, ts)
            assert at_transition is not result["on"], (period, anchor, on, off, ts)

    def test_the_example_from_the_page(self):
        """09:00-21:00 at 17:17 UTC: on, off in 3 h 43 min."""
        ts = datetime.datetime(2026, 12, 15, 17, 17, tzinfo=datetime.UTC).timestamp()
        result = js("status", 1440, None, "09:00", "21:00", ts * 1000)
        assert result == {"on": True, "msToNext": (3 * 60 + 43) * 60000}
        assert js("durationLabel", result["msToNext"]) == "3 h 43 min"

    def test_same_on_and_off_is_constant_light(self):
        assert js("status", 1440, None, "09:00", "09:00", NOW * 1000) == {
            "on": True,
            "msToNext": None,
        }

    def test_firmware_zero_anchor_means_no_anchor(self):
        """Discovered units report anchor 0 for a clock-driven schedule."""
        with_zero = js("status", 1440, 0, "09:00", "21:00", NOW * 1000)
        without = js("status", 1440, None, "09:00", "21:00", NOW * 1000)
        assert with_zero == without

    @pytest.mark.parametrize(
        "args",
        [
            [1440, None, "", ""],  # constant darkness
            [1440, None, "09:00", None],
            [1440, None, "nine", "21:00"],
            [1680, None, "00:00", "14:00"],  # not 24 h and no anchor: refused
        ],
    )
    def test_no_readable_schedule_gives_no_status(self, args):
        assert js("status", *args, NOW * 1000) is None
        period, anchor, on, off = args
        assert node_says_on(period, anchor, on or "", off or "", NOW) is False

    def test_missing_period_defaults_to_24h(self):
        expected = js("status", 1440, None, "09:00", "21:00", NOW * 1000)
        assert js("status", None, None, "09:00", "21:00", NOW * 1000) == expected
        assert js("status", "", None, "09:00", "21:00", NOW * 1000) == expected


class TestDurationLabel:
    @pytest.mark.parametrize(
        ("ms", "label"),
        [
            (1, "1 min"),  # never "0 min"
            (59_000, "1 min"),
            (60_000, "1 min"),
            (60_001, "2 min"),  # rounded up: "off in 2 min" is still true
            (43 * 60_000, "43 min"),
            (3_600_000, "1 h"),
            (3_600_001, "1 h 1 min"),
            (13_380_000, "3 h 43 min"),
            (47 * 3_600_000 + 59 * 60_000, "47 h 59 min"),
        ],
    )
    def test_label(self, ms, label):
        assert js("durationLabel", ms) == label


class TestNormalise:
    """Older records hold a lights_on offset; the form moves ZT0 onto lights-on."""

    @pytest.mark.parametrize(
        ("period", "on", "off"),
        [
            (1260, "09:00", "18:00"),
            (1260, "18:00", "02:00"),  # light phase across the end of the cycle
            (1800, "09:00", "00:00"),  # the 30 h record on the production node
            (1680, "00:00", "14:00"),  # already as the form writes it
        ],
    )
    def test_no_transition_moves(self, period, on, off):
        cycle = js("normalise", period, ANCHOR, on, off)
        light = cycle["lightMin"]
        new_anchor = cycle["anchorMs"] / 1000
        new_off = f"{light // 60:02d}:{light % 60:02d}"
        assert 0 < light < period
        for ts in MOMENTS:
            assert node_says_on(period, new_anchor, "00:00", new_off, ts) is (
                node_says_on(period, ANCHOR, on, off, ts)
            )

    def test_already_normal_record_is_left_alone(self):
        assert js("normalise", 1680, ANCHOR, "00:00", "14:00") == {
            "anchorMs": ANCHOR * 1000,
            "lightMin": 840,
        }

    def test_unreadable_times_give_no_light_phase(self):
        assert js("normalise", 1680, ANCHOR, "", "")["lightMin"] == 0
        # lights_on == lights_off is constant light: not a light and a dark phase
        assert js("normalise", 1680, ANCHOR, "05:00", "05:00")["lightMin"] == 0


class TestProblem:
    def test_valid_cycle(self):
        assert js("problem", 1680, 840, ANCHOR * 1000) == ""

    @pytest.mark.parametrize(
        ("period", "light", "anchor_ms", "word"),
        [
            (30, 10, ANCHOR * 1000, "period"),
            (49 * 60, 600, ANCHOR * 1000, "period"),
            (1680, 0, ANCHOR * 1000, "hours"),
            (1680, None, ANCHOR * 1000, "hours"),
            (1200, 1200, ANCHOR * 1000, "less than the whole cycle"),
            (1200, 1260, ANCHOR * 1000, "less than the whole cycle"),
            (2880, 1440, ANCHOR * 1000, "24 hours"),  # not storable as HH:MM
            (1680, 840, None, "ZT0"),
        ],
    )
    def test_rejected(self, period, light, anchor_ms, word):
        assert word in js("problem", period, light, anchor_ms)

    def test_what_the_form_stores_can_be_read_back_by_the_node(self):
        """The longest light phase the form accepts still parses as HH:MM."""
        light = 23 * 60 + 59
        assert js("problem", 2880, light, ANCHOR * 1000) == ""
        stored = js("minutesToHHMM", light)
        assert schedule._parse_hhmm(stored) == datetime.time(23, 59)


class TestPlot:
    """The picture: one row per UTC day, light bars clipped to the day."""

    @staticmethod
    def light_minutes(plot):
        """Minutes of light drawn in each row, from the bar widths."""
        return [
            round(sum(bar["w"] for bar in row["bars"]) / plot["plotWidth"] * 1440)
            for row in plot["rows"]
        ]

    def test_invalid_cycle_draws_nothing(self):
        assert js("plot", 1680, 1700, ANCHOR * 1000, NOW * 1000) is None
        assert js("plot", 1680, 840, None, NOW * 1000) is None

    def test_bars_match_the_node_minute_by_minute(self):
        """Light drawn in each row equals the minutes the node says are lit."""
        period, light = 1680, 840
        plot = js("plot", period, light, ANCHOR * 1000, NOW * 1000, {"days": 9})
        assert len(plot["rows"]) == 9
        drawn = self.light_minutes(plot)
        for index, minutes in enumerate(drawn):
            day_start = plot["startMs"] / 1000 + index * DAY
            lit = sum(
                node_says_on(period, ANCHOR, "00:00", "14:00", day_start + m * 60)
                for m in range(1440)
            )
            assert minutes == lit, plot["rows"][index]["label"]

    def test_bars_stay_inside_the_row(self):
        plot = js("plot", 1350, 675, ANCHOR * 1000, NOW * 1000, {"days": 40})
        left, right = plot["left"], plot["left"] + plot["plotWidth"]
        for row in plot["rows"]:
            for bar in row["bars"]:
                assert bar["w"] > 0
                assert left - 0.01 <= bar["x"]
                assert bar["x"] + bar["w"] <= right + 0.02

    def test_zt0_recent_rows_start_on_its_day(self):
        """ZT0 two days ago: the rows start there and reach past today."""
        plot = js("plot", 1680, 840, ANCHOR * 1000, NOW * 1000)
        assert plot["rows"][0]["label"] == "Sun 13 Dec"
        assert plot["rows"][0]["zt0"] is not None
        assert [row["today"] for row in plot["rows"]].index(True) == 2
        assert plot["rows"][2]["now"] is not None
        assert plot["hasBefore"] is False
        # the cycle that starts at ZT0 is the first real one, not "before"
        assert not any(bar["before"] for row in plot["rows"] for bar in row["bars"])
        # 28 h realigns with the clock every 7 days; 8 rows show it, plus the lead
        assert plot["days"] == 10
        assert "every 7 days (6 cycles)" in plot["summary"]
        assert "4 h later" in plot["summary"]

    def test_zt0_long_ago_rows_start_today(self):
        """A sheet for the door of an incubator set up months ago starts today."""
        old = ANCHOR - 75 * DAY
        plot = js("plot", 1680, 840, old * 1000, NOW * 1000)
        assert plot["rows"][0]["label"] == "Tue 15 Dec"
        assert plot["rows"][0]["today"] is True
        assert all(row["zt0"] is None for row in plot["rows"])
        assert plot["hasBefore"] is False

    def test_zt0_ahead_shows_the_days_until_then_as_before(self):
        ahead = datetime.datetime(2026, 12, 17, 9, 0, tzinfo=datetime.UTC).timestamp()
        plot = js("plot", 1350, 720, ahead * 1000, NOW * 1000)
        assert plot["rows"][0]["label"] == "Tue 15 Dec"
        assert plot["rows"][2]["zt0"] is not None
        assert plot["hasBefore"] is True
        assert all(bar["before"] for row in plot["rows"][:2] for bar in row["bars"])
        assert not any(bar["before"] for row in plot["rows"][3:] for bar in row["bars"])
        assert "1.5 h earlier" in plot["summary"]

    def test_zt0_far_ahead_rows_start_on_its_day(self):
        ahead = NOW + 30 * DAY
        plot = js("plot", 1680, 840, ahead * 1000, NOW * 1000)
        assert plot["rows"][0]["zt0"] is not None
        assert not any(row["today"] for row in plot["rows"])

    def test_days_and_first_day_can_be_chosen(self):
        first = datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC).timestamp()
        plot = js(
            "plot",
            1680,
            840,
            ANCHOR * 1000,
            NOW * 1000,
            {"days": 10, "startMs": first * 1000},
        )
        assert plot["days"] == 10
        assert [row["label"] for row in plot["rows"]][:2] == ["Fri 1 Jan", "Sat 2 Jan"]
        assert plot["height"] > 10 * plot["rowHeight"]
        assert "are shown" not in plot["summary"]

    def test_days_are_capped(self):
        plot = js("plot", 1680, 840, ANCHOR * 1000, NOW * 1000, {"days": 5000})
        assert plot["days"] == 120
        assert len(plot["rows"]) == 120

    def test_long_realignment_says_what_is_shown(self):
        """23.5 h realigns after 47 days; the automatic picture shows 14."""
        plot = js("plot", 1410, 700, ANCHOR * 1000, None)
        assert len(plot["rows"]) == 14
        assert "every 47 days (48 cycles)" in plot["summary"]
        assert "The first 14 days are shown" in plot["summary"]

    def test_axis_spans_the_day(self):
        plot = js("plot", 1680, 840, ANCHOR * 1000, NOW * 1000)
        assert [tick["label"] for tick in plot["axis"]] == [
            "00:00",
            "06:00",
            "12:00",
            "18:00",
            "24:00",
        ]
        assert plot["axis"][0]["x"] == plot["left"]
        assert plot["axis"][-1]["x"] == plot["left"] + plot["plotWidth"]


class TestTimeHelpers:
    @pytest.mark.parametrize(
        ("text", "minutes"),
        [("00:00", 0), ("09:30", 570), ("23:59", 1439), ("7:05", 425)],
    )
    def test_hhmm_round_trip(self, text, minutes):
        assert js("hhmmToMinutes", text) == minutes
        assert js("minutesToHHMM", minutes) == f"{minutes // 60:02d}:{minutes % 60:02d}"

    @pytest.mark.parametrize("bad", ["", "9", "nine:00", "09:75", None])
    def test_unreadable_time(self, bad):
        assert js("hhmmToMinutes", bad) is None

    @pytest.mark.parametrize(
        ("minutes", "label"), [(840, "14"), (810, "13.5"), (800, "13.33"), (0, "0")]
    )
    def test_hours_label(self, minutes, label):
        assert js("hoursLabel", minutes) == label
