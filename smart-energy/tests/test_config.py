import json
import tempfile
import unittest
from pathlib import Path

from emulator.config import build_nodes, load_config

PROJECT = Path(__file__).resolve().parent.parent


class ConfigTests(unittest.TestCase):
    def test_default_config_builds_all_plugs(self):
        nodes = build_nodes(load_config(PROJECT / "config" / "plugs.json"))
        self.assertEqual([node.name for node in nodes],
                         ["fridge", "washing_machine", "dishwasher", "kettle", "tv",
                          "pc", "laptop_charger", "phone_charger", "air_fryer"])

    def test_plug_names_must_be_topic_safe_and_unique(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bad.json"
            for plugs in ([{"name": "a/b", "appliance": "tv"}],
                          [{"name": "tv", "appliance": "tv"}, {"name": "tv", "appliance": "tv"}]):
                path.write_text(json.dumps({"plugs": plugs}))
                with self.assertRaises(ValueError):
                    build_nodes(load_config(path))


if __name__ == "__main__":
    unittest.main()
