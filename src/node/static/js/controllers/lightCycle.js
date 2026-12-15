/**
 * Light cycles that are not 24 h long: the arithmetic behind the incubator
 * form, kept free of Angular so it can be run on its own.
 *
 * A cycle is stored as (period, ZT0, lights_on offset, lights_off offset).
 * The form always writes lights_on = 00:00, so ZT0 is the moment the lights
 * first come on and lights_off is how long they stay on. Everything here is
 * UTC, the zone the ethoscopes keep.
 */
(function (root) {
    'use strict';

    var DAY_MIN = 1440;
    var MIN_MS = 60000;
    var DAY_MS = DAY_MIN * MIN_MS;
    var MAX_DAYS = 120;
    var WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
    var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                  'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

    function pad(n) { return (n < 10 ? '0' : '') + n; }

    /** "HH:MM" -> minutes, or null. */
    function hhmmToMinutes(str) {
        if (str === null || str === undefined) return null;
        var parts = String(str).split(':');
        if (parts.length < 2) return null;
        var h = parseInt(parts[0], 10), m = parseInt(parts[1], 10);
        if (isNaN(h) || isNaN(m) || h < 0 || m < 0 || m > 59) return null;
        return h * 60 + m;
    }

    function minutesToHHMM(min) {
        min = Math.round(min);
        return pad(Math.floor(min / 60)) + ':' + pad(min % 60);
    }

    /** 14 -> "14", 13.5 -> "13.5", 13.3333 -> "13.33". */
    function hoursLabel(minutes) {
        return String(Math.round(minutes / 60 * 100) / 100);
    }

    function gcd(a, b) { while (b) { var t = a % b; a = b; b = t; } return a; }

    /**
     * Rewrite a stored cycle so that ZT0 is lights-on. Older records could
     * hold a lights_on offset other than zero; moving ZT0 forward by that
     * offset leaves every transition where it was.
     *
     * Returns {anchorMs, lightMin}. lightMin is 0 when the record cannot be
     * read as a light phase followed by a dark one.
     */
    function normalise(periodMin, anchorS, lightsOn, lightsOff) {
        var on = hhmmToMinutes(lightsOn), off = hhmmToMinutes(lightsOff);
        if (on === null || off === null) return { anchorMs: anchorS * 1000, lightMin: 0 };
        var light = ((off - on) % periodMin + periodMin) % periodMin;
        return { anchorMs: anchorS * 1000 + on * MIN_MS, lightMin: light };
    }

    /**
     * Whether the lights are on at nowMs and how long until they change.
     * The same decision as the node's is_light_on, the ethoscope's light
     * daemon and the incubator firmware: a 24 h cycle with no anchor runs on
     * the clock (UTC), anything else on its phase since the anchor.
     *
     * Returns {on, msToNext}, msToNext null when the light never changes
     * (lights_on == lights_off means always on), or null when the record
     * holds no schedule that can be read.
     */
    function status(periodMin, anchorS, lightsOn, lightsOff, nowMs) {
        var on = hhmmToMinutes(lightsOn), off = hhmmToMinutes(lightsOff);
        if (on === null || off === null) return null;
        var period = parseInt(periodMin, 10);
        if (!isFinite(period) || period <= 0) period = DAY_MIN;
        var anchored = (anchorS !== null && anchorS !== undefined && anchorS !== '' && Number(anchorS) !== 0);
        if (!anchored && period !== DAY_MIN) return null;

        var periodMs = period * MIN_MS;
        var origin = anchored ? Number(anchorS) * 1000 : 0;   // the epoch is a UTC midnight
        var phase = ((nowMs - origin) % periodMs + periodMs) % periodMs;
        var onMs = on * MIN_MS, offMs = off * MIN_MS;

        if (onMs === offMs) return { on: true, msToNext: null };
        var isOn = onMs < offMs ? (phase >= onMs && phase < offMs)
                                : (phase >= onMs || phase < offMs);
        var target = isOn ? offMs : onMs;
        var wait = ((target - phase) % periodMs + periodMs) % periodMs;
        return { on: isOn, msToNext: wait };
    }

    /** 13380000 -> "3 h 43 min". Rounded up, so it never reads "0 min". */
    function durationLabel(ms) {
        var minutes = Math.max(1, Math.ceil(ms / MIN_MS));
        var h = Math.floor(minutes / 60), m = minutes % 60;
        if (h === 0) return m + ' min';
        return h + ' h' + (m ? ' ' + m + ' min' : '');
    }

    /** Why this cycle cannot be saved, or '' when it can. */
    function problem(periodMin, lightMin, anchorMs) {
        if (!isFinite(periodMin) || periodMin < 60 || periodMin > 48 * 60) {
            return 'The period must be between 1 and 48 hours.';
        }
        if (!isFinite(lightMin) || lightMin <= 0) {
            return 'Set how many hours the lights stay on in each cycle.';
        }
        if (lightMin >= periodMin) {
            return 'The lights must be on for less than the whole cycle.';
        }
        if (lightMin >= DAY_MIN) {
            return 'The lights cannot stay on for 24 hours or more in one cycle.';
        }
        if (anchorMs === null || anchorMs === undefined || !isFinite(anchorMs)) {
            return 'Set the date and time of the first lights-on (ZT0).';
        }
        return '';
    }

    /**
     * Geometry for the picture of the cycle against the clock: one row per
     * UTC day, starting on the day of ZT0, for as long as the cycle takes to
     * come back to the same clock time (capped at maxDays). When ZT0 is within
     * a week of today the rows cover both: the lights follow the cycle before
     * ZT0 as well, and that is what the animals get meanwhile. A ZT0 further
     * back is of no use on a sheet for the door, so the rows start today.
     *
     * opts.days and opts.startMs override the length and the first day.
     */
    function plot(periodMin, lightMin, anchorMs, nowMs, opts) {
        if (problem(periodMin, lightMin, anchorMs)) return null;
        opts = opts || {};
        var width = opts.width || 640;
        var left = 74, right = 16, top = 18, rowHeight = 13, rowGap = 4;
        var plotWidth = width - left - right;
        var maxDays = opts.maxDays || 14;

        // Days until lights-on is back at the same clock time.
        var realignDays = periodMin / gcd(DAY_MIN, Math.round(periodMin));
        var realignCycles = realignDays * DAY_MIN / periodMin;
        var shownDays = Math.max(4, Math.min(maxDays, realignDays + 1));

        var periodMs = periodMin * MIN_MS, lightMs = lightMin * MIN_MS;
        var start = Math.floor(anchorMs / DAY_MS) * DAY_MS;
        var today = (nowMs !== null && nowMs !== undefined)
            ? Math.floor(nowMs / DAY_MS) * DAY_MS : null;
        var anchorDay = start, lead = 0;
        if (today !== null && Math.abs(anchorDay - today) <= 7 * DAY_MS) {
            start = Math.min(anchorDay, today);
            lead = Math.abs(anchorDay - today) / DAY_MS;
        } else if (today !== null && anchorDay < today) {
            start = today;
        }
        var nDays = shownDays + lead;
        var custom = false;
        if (isFinite(opts.startMs) && opts.startMs !== null && opts.startMs !== undefined) {
            start = Math.floor(opts.startMs / DAY_MS) * DAY_MS;
            nDays = shownDays;
        }
        if (isFinite(opts.days) && opts.days >= 1) {
            nDays = Math.min(MAX_DAYS, Math.round(opts.days));
            custom = true;
        }
        var x = function (ms, dayStart) {
            return Math.round((left + (ms - dayStart) / DAY_MS * plotWidth) * 100) / 100;
        };

        var rows = [], hasBefore = false;
        for (var d = 0; d < nDays; d++) {
            var dayStart = start + d * DAY_MS, dayEnd = dayStart + DAY_MS;
            var date = new Date(dayStart);
            var row = {
                y: top + d * (rowHeight + rowGap),
                label: WEEKDAYS[date.getUTCDay()] + ' ' + date.getUTCDate() + ' '
                       + MONTHS[date.getUTCMonth()],
                today: dayStart === today,
                bars: [],
                zt0: (anchorMs >= dayStart && anchorMs < dayEnd) ? x(anchorMs, dayStart) : null,
                now: (nowMs >= dayStart && nowMs < dayEnd) ? x(nowMs, dayStart) : null
            };
            // Every light phase that touches this day, including those the
            // cycle implies before ZT0.
            var k = Math.floor((dayStart - anchorMs) / periodMs) - 1;
            for (; anchorMs + k * periodMs < dayEnd; k++) {
                var a = Math.max(anchorMs + k * periodMs, dayStart);
                var b = Math.min(anchorMs + k * periodMs + lightMs, dayEnd);
                if (b <= a) continue;
                row.bars.push({ x: x(a, dayStart), w: Math.round((b - a) / DAY_MS * plotWidth * 100) / 100,
                                before: k < 0 });
                if (k < 0) hasBefore = true;
            }
            rows.push(row);
        }

        var axis = [], grid = [];
        for (var h = 0; h <= 24; h += 6) {
            var gx = Math.round((left + h / 24 * plotWidth) * 100) / 100;
            axis.push({ x: gx, label: pad(h) + ':00' });
            if (h > 0 && h < 24) grid.push(gx);
        }

        var shift = periodMin - DAY_MIN;
        var summary = 'Lights-on comes ' + hoursLabel(Math.abs(shift)) + ' h '
            + (shift > 0 ? 'later' : 'earlier') + ' on the clock each cycle';
        if (realignDays <= 60) {
            var clock = new Date(anchorMs);
            summary += ' and is back at ' + pad(clock.getUTCHours()) + ':' + pad(clock.getUTCMinutes())
                + ' every ' + realignDays + ' days (' + realignCycles + ' cycles)';
        }
        summary += '.';
        if (!custom && realignDays + 1 > shownDays) summary += ' The first ' + shownDays + ' days are shown.';

        return {
            width: width,
            height: top + nDays * (rowHeight + rowGap),
            left: left,
            plotWidth: plotWidth,
            rowHeight: rowHeight,
            rows: rows,
            days: nDays,
            startMs: start,
            axis: axis,
            grid: grid,
            hasBefore: hasBefore,
            summary: summary
        };
    }

    var api = {
        hhmmToMinutes: hhmmToMinutes,
        minutesToHHMM: minutesToHHMM,
        hoursLabel: hoursLabel,
        normalise: normalise,
        problem: problem,
        status: status,
        durationLabel: durationLabel,
        plot: plot,
        MAX_DAYS: MAX_DAYS
    };
    root.EthoscopeLightCycle = api;
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
