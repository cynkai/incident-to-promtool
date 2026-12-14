from decimal import Decimal
import unittest

from incident_to_promtool import collect_series, sample_timestamp_ms, timestamp_ms


def matrix(timestamp, value):
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [{"metric": {"__name__": "requests_total"}, "values": [[timestamp, value]]}],
        },
    }


class CaptureMergeTests(unittest.TestCase):
    def test_timestamp_precision_is_checked_before_decimal_rounding_or_iso_truncation(self):
        self.assertEqual(sample_timestamp_ms(Decimal("1735689600.1230000000000000000000")), 1735689600123)
        self.assertEqual(sample_timestamp_ms(Decimal("-1e-3")), -1)
        for value in ("1735689600.1230000000000000001", "1e-1000100", "1e1000100", "NaN"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "millisecond precision"):
                collect_series([matrix(Decimal(value), "1")], 0, 1735689600123, 1, False)
        for suffix in (".123000001Z", "+01:00:00.0000001"):
            with self.subTest(suffix=suffix), self.assertRaisesRegex(ValueError, "millisecond precision"):
                timestamp_ms("2025-01-01T00:00:00" + suffix)

    def test_equal_numeric_values_from_overlapping_selectors_are_deduplicated(self):
        records, shift = collect_series([matrix(31, "1"), matrix(31, "1.0")], 1000, 61000, 30000, False)

        self.assertEqual(records, [{"series": "requests_total", "values": "_ 1"}])
        self.assertEqual(shift, 0)

    def test_disagreement_at_same_timestamp_is_reported(self):
        with self.assertRaisesRegex(ValueError, "conflicting values for requests_total"):
            collect_series([matrix(31, "1"), matrix(31, "2")], 1000, 61000, 30000, False)

    def test_round_up_still_rejects_distinct_timestamps_in_one_slot(self):
        with self.assertRaisesRegex(ValueError, "multiple samples land in one fixture slot"):
            collect_series([matrix(30, "1"), matrix(31, "1.0")], 1000, 61000, 30000, True)
