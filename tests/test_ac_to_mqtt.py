"""Regression tests for the failure paths that used to take the daemon down.

No network, no broker: every device is a stub. These cover exactly the three
bugs seen in production -- a raising paho callback killing the network thread,
an upper-case MAC in the config never matching a command topic, and one
unreachable air conditioner aborting startup for all the others.
"""

import logging
import sys
import types

import pytest

import broadlink_ac_mqtt.AcToMqtt as ac_to_mqtt
import monitor


MAC = "aabbccddeeff"


class FakeDevice:
    def __init__(self, mac=MAC):
        self.status = {"macaddress": mac}
        self.calls = []

    def set_temperature(self, value):
        self.calls.append(("set_temperature", value))
        return None

    def switch_on(self):
        self.calls.append(("switch_on",))
        return None


def make_msg(topic, payload=b"21"):
    return types.SimpleNamespace(topic=topic, payload=payload)


def make_ac(devices=None, **config):
    config.setdefault("update_interval", 10)
    config.setdefault("mqtt_topic_prefix", "aircon/")
    ac = ac_to_mqtt.AcToMqtt(config)
    ##Left untouched when devices is None, so the __init__ default is what the
    ##test exercises -- that is the pre-start() state the paho thread sees.
    if devices is not None:
        ac.device_objects = devices
    return ac


def test_command_before_start_is_ignored():
    """connect_mqtt() starts the paho thread before start() assigns the map."""
    ac = make_ac()
    assert ac.device_objects == {}
    ac._on_mqtt_message(None, None, make_msg("aircon/%s/temp/set" % MAC))


def test_callback_never_raises(monkeypatch):
    """paho drops its network thread if on_message raises -- it must not."""
    ac = make_ac({MAC: FakeDevice()})

    def boom(*args, **kwargs):
        raise RuntimeError("dispatch exploded")

    monkeypatch.setattr(ac, "_handle_mqtt_message", boom)
    ac._on_mqtt_message(None, None, make_msg("aircon/%s/temp/set" % MAC))


@pytest.mark.parametrize("topic,payload", [
    ("set", b"21"),                             # topic too short to split
    ("aircon/set", b"21"),
    ("aircon/%s/temp/set" % MAC, b"\xff\xfe"),   # payload is not ascii
])
def test_undecodable_message_is_logged_not_raised(caplog, topic, payload):
    """These reach the outer guard now, which names the topic and logs a
    traceback; the inner catch that used to swallow them first reported a bare
    exception with neither."""
    ac = make_ac({MAC: FakeDevice()})
    with caplog.at_level(logging.DEBUG, logger=ac_to_mqtt.logger.name):
        ac._on_mqtt_message(None, None, make_msg(topic, payload))

    guarded = [r for r in caplog.records
               if r.levelno >= logging.ERROR and "Error handling message" in r.getMessage()]
    assert len(guarded) == 1
    assert topic in guarded[0].getMessage()


def test_unknown_device_is_ignored():
    """A command for a skipped/not-yet-started device must not raise."""
    ac = make_ac({})
    ac._on_mqtt_message(None, None, make_msg("aircon/deadbeefcafe/power/set", b"on"))


def test_upper_case_mac_in_topic_matches_lower_case_device():
    """ac_db reports macaddress lower-cased, so lookups must be too."""
    device = FakeDevice()
    ac = make_ac({MAC: device})
    ac._on_mqtt_message(None, None, make_msg("aircon/%s/temp/set" % MAC.upper(), b"22"))
    assert device.calls == [("set_temperature", 22.0)]


def test_make_device_objects_skips_unreachable_and_lower_cases_key(monkeypatch):
    """One dead unit must not stop the others being created."""
    attempts = []

    def gendevice(devtype, host, mac, name=None, update_interval=0):
        attempts.append(host)
        if host[0] == "10.0.0.1":
            raise ac_to_mqtt.broadlink.ConnectError("unreachable")
        return FakeDevice()

    monkeypatch.setattr(ac_to_mqtt.broadlink, "gendevice", gendevice)
    ac = make_ac()
    objects = ac.make_device_objects([
        {"mac": "AABBCCDDEEFF", "ip": "10.0.0.1", "port": 80, "name": "dead"},
        {"mac": "112233445566", "ip": "10.0.0.2", "port": 80, "name": "alive"},
    ])

    assert list(objects) == ["112233445566"]
    assert attempts.count(("10.0.0.1", 80)) == ac.device_startup_attempts


@pytest.mark.parametrize("configured", [
    "aabbccddeeff", "AABBCCDDEEFF", "AaBbCcDdEeFf", "aa bb cc dd ee ff",
])
def test_device_key_always_matches_what_ac_db_reports(monkeypatch, configured):
    """The map key must equal status['macaddress'], or commands never match."""
    monkeypatch.setattr(
        ac_to_mqtt.broadlink, "gendevice",
        lambda devtype, host, mac, name=None, update_interval=0: FakeDevice(
            ''.join(format(x, '02x') for x in mac)),
    )
    ac = make_ac()
    objects = ac.make_device_objects(
        [{"mac": configured, "ip": "10.0.0.1", "port": 80, "name": "ac"}])

    ##Both an independent literal and ac_db's own formula, so this cannot pass
    ##just because the stub echoes back whatever key the code chose.
    assert list(objects) == [MAC]
    assert list(objects) == [objects[MAC].status["macaddress"]]


@pytest.mark.parametrize("bad", [
    {"mac": MAC, "ip": None, "port": 80, "name": "n"},
    {"mac": MAC, "ip": "", "port": 80, "name": "n"},
    {"mac": MAC, "ip": {"nested": "shape"}, "port": 80, "name": "n"},
    {"mac": MAC, "ip": "10.0.0.1", "port": True, "name": "n"},
    {"mac": MAC, "ip": "10.0.0.1", "port": float("inf"), "name": "n"},
    {"mac": MAC, "ip": "10.0.0.1", "port": "http", "name": "n"},
    {"mac": MAC, "ip": "10.0.0.1", "port": 0, "name": "n"},
    {"mac": MAC, "ip": "10.0.0.1", "port": -1, "name": "n"},
    {"mac": MAC, "ip": "10.0.0.1", "port": 70000, "name": "n"},
    {"mac": "nothex", "ip": "10.0.0.1", "port": 80, "name": "n"},
    {"mac": "aabb", "ip": "10.0.0.1", "port": 80, "name": "n"},
    {"mac": "", "ip": "10.0.0.1", "port": 80, "name": "n"},
    {"mac": MAC + "aabb", "ip": "10.0.0.1", "port": 80, "name": "n"},
    {"ip": "10.0.0.1", "port": 80, "name": "n"},
])
def test_parse_device_rejects_within_its_contract(bad):
    """Anything raised outside this tuple escapes both callers."""
    with pytest.raises((KeyError, TypeError, ValueError)):
        ac_to_mqtt.parse_device(bad)


@pytest.mark.parametrize("port,expected", [(80, 80), ("80", 80)])
def test_parse_device_accepts_a_quoted_port(port, expected):
    key, host, mac, name = ac_to_mqtt.parse_device(
        {"mac": MAC, "ip": "10.0.0.1", "port": port, "name": "n"})
    assert (key, host, name) == (MAC, ("10.0.0.1", expected), "n")


def test_recovery_pass_uses_a_single_attempt(monkeypatch):
    """monitor.py retries missing units every pass; five tries each would stall it."""
    attempts = []

    def gendevice(devtype, host, mac, name=None, update_interval=0):
        attempts.append(host)
        raise ac_to_mqtt.broadlink.ConnectError("still down")

    monkeypatch.setattr(ac_to_mqtt.broadlink, "gendevice", gendevice)
    ac = make_ac()
    entry = {"mac": MAC, "ip": "10.0.0.1", "port": 80, "name": "dead"}

    assert ac.make_device_objects([entry], attempts=1) == {}
    assert len(attempts) == 1


def test_malformed_device_entry_is_never_dialled(monkeypatch):
    """A bad MAC is permanent -- do not spend connection attempts on it."""
    called = []
    monkeypatch.setattr(
        ac_to_mqtt.broadlink, "gendevice",
        lambda *a, **kw: called.append(a) or FakeDevice(),
    )
    ac = make_ac()
    objects = ac.make_device_objects([
        {"mac": "nothex", "ip": "10.0.0.1", "port": 80, "name": "typo"},
        {"ip": "10.0.0.2", "port": 80, "name": "no mac key"},
        {"mac": "112233445566", "ip": "10.0.0.3", "port": 80, "name": "fine"},
    ])

    assert list(objects) == ["112233445566"]
    assert len(called) == 1


def test_start_keeps_the_callers_dict_so_recovery_is_visible(monkeypatch):
    """recover_missing_devices() fills the map in place; identity must survive."""
    monkeypatch.setattr(ac_to_mqtt.time, "sleep", lambda _: None)
    ac = make_ac()
    devices = {}

    ac.start(ac.config, devices)
    devices["112233445566"] = FakeDevice("112233445566")

    assert ac.device_objects is devices
    ac._on_mqtt_message(None, None, make_msg("aircon/112233445566/temp/set", b"20"))
    assert devices["112233445566"].calls == [("set_temperature", 20.0)]


def test_start_never_leaves_the_map_none(monkeypatch):
    """self.device_objects is membership-tested by the paho thread."""
    monkeypatch.setattr(ac_to_mqtt.time, "sleep", lambda _: None)
    ac = make_ac()

    ac.start(ac.config)
    assert ac.device_objects == {}
    ac._on_mqtt_message(None, None, make_msg("aircon/%s/temp/set" % MAC))


@pytest.mark.parametrize("update_interval,expected", [
    (10, 10),
    (60, 60),
    ##0 means "poll flat out", which with nothing to poll is just a pegged core.
    (0, 1),
])
def test_start_paces_itself_when_no_devices(monkeypatch, update_interval, expected):
    """monitor.py loops on start() with no delay of its own -- do not busy-spin."""
    slept = []
    monkeypatch.setattr(ac_to_mqtt.time, "sleep", slept.append)
    ac = make_ac(update_interval=update_interval)

    assert ac.start(ac.config, {}) == 0
    assert slept == [expected]


def test_auto_discovery_with_no_devices_does_not_exit():
    """Killing the daemon here would undo the startup retry."""
    ac = make_ac(mqtt_auto_discovery_topic="homeassistant")
    ac.publish_mqtt_auto_discovery({})


class RecordingAc:
    """Stands in for AcToMqtt so the monitor-side recovery pass can be driven."""

    def __init__(self, comes_back=()):
        self.comes_back = dict(comes_back)
        self.asked = []

    def make_device_objects(self, device_list, attempts=None):
        self.asked.append(([d.get("mac") for d in device_list], attempts))
        return {
            bytearray.fromhex(d["mac"]).hex(): self.comes_back[d["mac"]]
            for d in device_list if d["mac"] in self.comes_back
        }


def entry(mac, ip="10.0.0.1"):
    return {"mac": mac, "ip": ip, "port": 80, "name": mac}


def test_recovery_rebuilds_only_the_absent_device():
    """A healthy unit must keep its authenticated session, not be re-created."""
    healthy = FakeDevice()
    ac = RecordingAc(comes_back={"112233445566": FakeDevice("112233445566")})
    devices = {MAC: healthy}
    config = {"devices": [entry(MAC), entry("112233445566")]}

    assert monitor.recover_missing_devices(ac, config, devices) is True
    assert ac.asked == [(["112233445566"], 1)]
    assert devices[MAC] is healthy
    assert sorted(devices) == ["112233445566", MAC]


def test_recovery_is_a_noop_once_every_device_is_present():
    ac = RecordingAc()
    devices = {MAC: FakeDevice()}

    assert monitor.recover_missing_devices(ac, config_for(MAC), devices) is False
    assert ac.asked == []


def test_recovery_never_retries_a_malformed_entry():
    """Otherwise the 'malformed' error repeats every pass, forever."""
    ac = RecordingAc()
    devices = {}
    config = {"devices": [
        entry("nothex"),                              # unparseable MAC
        {"ip": "10.0.0.2", "port": 80},               # no MAC at all
        entry(MAC, ip=None),                          # valid MAC, unusable ip
        {"mac": "112233445566", "ip": "10.0.0.3", "port": "http", "name": "x"},
    ]}

    assert monitor.recover_missing_devices(ac, config, devices) is False
    assert ac.asked == []


def test_recovery_reports_no_growth_when_the_device_is_still_down():
    ac = RecordingAc()
    devices = {}

    assert monitor.recover_missing_devices(ac, config_for(MAC), devices) is False
    assert ac.asked == [([MAC], 1)]
    assert devices == {}


def config_for(*macs):
    return {"devices": [entry(m) for m in macs]}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
