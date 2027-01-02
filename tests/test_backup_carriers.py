"""Synthetic WhentoFly route results. No external requests."""

from pathlib import Path
import tomllib
import unittest

from backup_carriers import carriers


CFG = tomllib.loads((Path(__file__).resolve().parents[1] / "config.toml").read_text(encoding="utf-8"))
ROW = dict(airline="SQ", airline_name="Singapore Airlines", transfers=1,
           flight_numbers=["sq 26", "LH-1234"], return_transfers=0, return_flight_numbers=["SQ325"])


class CarrierChecks(unittest.TestCase):
    def test_known_legs_in_order_with_optional_name_or_code(self):
        self.assertEqual(carriers(ROW, CFG, True), "Singapore Airlines, Lufthansa")
        for value in ("SQ", "Singapore Airlines"):
            one_way = dict(airline=value, transfers=0, flight_numbers=["SQ26"])
            self.assertEqual(carriers(one_way, CFG, False), "Singapore Airlines")
            self.assertIsNone(carriers(one_way, CFG, True))
        self.assertEqual(carriers(dict(airline="ANA", transfers=0, flight_numbers=["NH802"]), CFG, False),
                         "All Nippon Airways")

    def test_ineligible_marketing_carrier_on_either_leg(self):
        for code in ("TR", "UO", "FD", "VJ", "JQ", "6E", "U2", "W6", "FR", "EW"):
            with self.subTest(code=code):
                self.assertIsNone(carriers(dict(ROW, flight_numbers=["SQ123", code + "1"]), CFG, True))
                self.assertIsNone(carriers(dict(ROW, return_flight_numbers=[code + "2"]), CFG, True))

    def test_missing_ambiguous_and_malformed_data(self):
        for changed in [
            dict(airline=None), dict(airline="Unknown"), dict(airline_name="Scoot"),
            dict(airline_name="Lufthansa"), dict(airline_name=["SQ"]),
            dict(transfers=None), dict(return_transfers=False), dict(transfers=-1),
            dict(flight_numbers=["SQ26"]), dict(flight_numbers=["SQ26", "ZZ123"]),
            dict(flight_numbers=["SQ26", 123]), dict(flight_numbers=["SQ26", "LH123 / TR456"]),
            dict(return_flight_numbers=None), dict(return_flight_numbers="SQ325"),
            dict(return_flight_numbers=["SQ325", "TR1"]), dict(return_flight_numbers=["LH"]),
        ]:
            with self.subTest(changed=changed):
                self.assertIsNone(carriers(dict(ROW, **changed), CFG, True))

    def test_exclusions_follow_configuration(self):
        for name in ("Lufthansa", "LH"):
            self.assertIsNone(carriers(ROW, {"search": {"exclude_airlines": [name]}}, True))
        self.assertEqual(carriers(dict(ROW, return_flight_numbers=["TR2"]), {"search": {}}, True),
                         "Singapore Airlines, Lufthansa, Scoot")
