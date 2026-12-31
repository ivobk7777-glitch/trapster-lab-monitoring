"""Checks for the personality engine. Run from webui/:  python3 -m unittest discover -s tests -v"""
import copy, json, os, sys, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "engine"))
import appliance as eng

def load(p):
    with open(os.path.join(HERE, p)) as f:
        return json.load(f)

class LabRegression(unittest.TestCase):
    def test_lab_config_unchanged(self):
        """The 'lab as built' persona must give exactly today's hand-written Trapster config."""
        built = eng.build_trapster(load("appliance_lab.json"))
        today = load("../../honeypot/trapster.generated.conf")
        self.assertEqual(built, today)

class LabNetplan(unittest.TestCase):
    """The rendered netplan must match the installer file on the lab's honeypot (VM 102), apart from our header."""
    def test_lab_netplan_matches_installed_file(self):
        with open(os.path.join(HERE, "netplan_lab.yaml")) as f:
            expected = f.read()
        self.assertEqual(eng.render_decoy_netplan(load("appliance_lab.json")), expected)

    def test_no_mac_means_no_match_block(self):
        app = load("../appliance.example.json")
        text = eng.render_decoy_netplan(app)
        self.assertNotIn("match:", text)
        self.assertNotIn("set-name", text)

class OneBoxNetplan(unittest.TestCase):
    """The appliance: decoy and management on the same machine."""
    def setUp(self):
        self.app = load("../appliance.example.json"); self.app["layout"] = "one_box"
    def test_default_route_stays_with_management(self):
        eng.validate(self.app)
        text = eng.render_decoy_netplan(self.app)
        self.assertIn("  - to: default\n          via: 192.168.20.1\n          table: 100", text)
        self.assertIn("  - from: 192.168.20.10\n          table: 100", text)
        self.assertIn("ignore-carrier: true", text)      # no address -> Trapster binds to 0.0.0.0
        self.assertNotIn("nameservers", text)
        self.assertNotIn("eth1", text)                   # management has its own file
    def test_vlan(self):
        self.app["decoy"]["vlan"] = 20
        text = eng.render_decoy_netplan(self.app)
        self.assertIn("    eth0.20:", text); self.assertEqual(text.count("addresses: "), 1)
    def test_refusals(self):
        self.app["management"]["interface"] = "eth0"
        with self.assertRaises(eng.Invalid): eng.validate(self.app)
        self.app["management"]["interface"] = "eth1"; self.app["layout"] = "three_box"
        with self.assertRaises(eng.Invalid): eng.validate(self.app)

class Personas(unittest.TestCase):
    def setUp(self): self.app = load("../appliance.example.json")
    def test_every_selectable_persona_is_valid(self):
        for p in eng.list_personas():
            app = copy.deepcopy(self.app); app["decoy"]["role"] = p["role"]
            app["decoy"]["services"] = {}; app["advanced"]["overrides"] = {}
            eng.validate(app)
    def test_linux_server_shows_one_identity(self):
        cfg = eng.build_trapster(self.app)
        self.assertNotIn("rdp", cfg["services"]); self.assertNotIn("telnet", cfg["services"])
        self.assertEqual(cfg["services"]["http"][0]["skin"], "default_apache")
        self.assertEqual(cfg["services"]["https"][0]["common_name"], "app01.corp.local")
        self.assertNotIn("mysql", cfg["services"])          # switched off in the example
    def test_web_server_fills_windows_names(self):
        app = copy.deepcopy(self.app); app["decoy"].update(role="web_server", hostname="web01", services={})
        app["advanced"]["overrides"] = {}
        rdp = eng.build_trapster(app)["services"]["rdp"][0]
        self.assertEqual((rdp["ntlm_hostname"], rdp["ntlm_domain"]), ("WEB01", "CORP"))
    def test_render_all_files(self):
        for name, fn in eng.RENDERERS.items():
            self.assertTrue(fn(self.app).strip(), name)
        self.assertIn("fallback static_mgmt", eng.render_mgmt_dhcpcd(self.app))
        self.assertIn("MandatoryStartTLS", eng.render_grafana_smtp(self.app))
        a = copy.deepcopy(self.app); a["alerts"]["smtp_port"] = 465
        self.assertNotIn("STARTTLS", eng.render_grafana_smtp(a))

class Refusals(unittest.TestCase):
    """Bad input is refused with a message, never passed on."""
    CASES = [
        (("decoy", "hostname"), "web01; rm -rf /"),
        (("decoy", "hostname"), "a-very-long-hostname-x"),
        (("decoy", "address"), "192.168.20.0/24"),
        (("decoy", "address"), "300.1.1.1/24"),
        (("decoy", "gateway"), "10.0.0.1"),
        (("decoy", "vlan"), 5000),
        (("decoy", "role"), "../../etc/passwd"),
        (("management", "mode"), "auto"),
        (("management", "fallback_address"), "192.168.20.10/24"),
        (("alerts", "smtp_port"), 25),
        (("alerts", "recipients"), ["not-an-email"]),
        (("alerts", "from_name"), "Bob'; echo x"),
    ]
    def setUp(self): self.app = load("../appliance.example.json")
    def test_bad_values(self):
        for (sec, key), val in self.CASES:
            app = copy.deepcopy(self.app); app[sec][key] = val
            with self.assertRaises(eng.Invalid, msg=f"{sec}.{key}={val!r}"):
                eng.validate(app)
    def test_port_clash(self):
        app = copy.deepcopy(self.app); app["decoy"]["services"]["ssh"]["port"] = 80
        with self.assertRaises(eng.Invalid): eng.validate(app)
    def test_unknown_override(self):
        app = copy.deepcopy(self.app); app["advanced"]["overrides"] = {"http": {"skin": "evil"}}
        with self.assertRaises(eng.Invalid): eng.validate(app)
        app["advanced"]["overrides"] = {"ssh": {"logfile": "/etc/shadow"}}
        with self.assertRaises(eng.Invalid): eng.validate(app)
    def test_service_not_in_role(self):
        app = copy.deepcopy(self.app); app["decoy"]["services"] = {"rdp": {"enabled": True}}
        with self.assertRaises(eng.Invalid): eng.validate(app)

if __name__ == "__main__": unittest.main()
