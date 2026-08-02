"""Checks for the fixes adopted from downstream forks.

All pure logic: no device, no broker. Each test pins one behaviour that was
wrong before -- a truncated ambient reading, an unmapped swing mode reaching
Home Assistant as a bare integer, a discovery payload HA 2025+ rejects, and a
config without client_id blowing up at parse time.
"""

import collections
import logging

import broadlink_ac_mqtt.AcToMqtt as ac_to_mqtt
import broadlink_ac_mqtt.classes.broadlink.ac_db as ac_db
import monitor


MAC = "aabbccddeeff"


def payload(whole_byte, decimal_byte):
    """A 40-byte AcInfo payload carrying just the two temperature bytes."""
    buf = bytearray(40)
    buf[15] = whole_byte
    buf[31] = decimal_byte
    return buf


class FakeDevice:
    name = None

    def __init__(self, mac=MAC):
        self.status = {"macaddress": mac}


def test_ambient_temp_keeps_the_decimal():
    ##0b00100000 is the flag bit that is always set; 21 whole degrees, 4 tenths.
    assert ac_db.ac_db.decode_ambient_temp(payload(0b00100000 | 21, 4)) == 21.4


def test_ambient_temp_above_31_does_not_wrap():
    ##Bit 6 set: 32 + 3 = 35C. Reading only the low 5 bits reported 3C.
    assert ac_db.ac_db.decode_ambient_temp(payload(0b01100000 | 3, 0)) == 35.0


def run_get_ac_info(ambient_bytes, previous):
    """Drive the real get_ac_info() with the radio stubbed out.

    Only send_packet and decrypt touch hardware; everything the reading depends
    on -- the error code, the length guard, the truthiness guard -- is the
    shipping code.
    """
    device = object.__new__(ac_db.ac_db)
    device.logger = logging.getLogger("test")
    device.status = collections.defaultdict(int, ambient_temp=previous)
    ##get_ac_info drops the first two bytes before indexing, so pad by two.
    decrypted = bytearray(2) + payload(*ambient_bytes)
    device.send_packet = lambda command, payload: bytearray(0x38)
    device.decrypt = lambda data: decrypted
    device.get_ac_info()
    return device.status["ambient_temp"]


def test_zero_ambient_reading_keeps_the_previous_one():
    """Zeroed bytes mean the unit is not reporting, not that the room is 0C."""
    assert run_get_ac_info((0, 0), previous=23.4) == 23.4


def test_real_ambient_reading_replaces_the_previous_one():
    assert run_get_ac_info((0b00100000 | 21, 4), previous=23.4) == 21.4


def nice_status(**status):
    ##make_nice_status reads ~20 status keys and self.status as well, so bypass
    ##__init__ and default the rest to 0 rather than spelling every key out.
    device = object.__new__(ac_db.ac_db)
    device.logger = logging.getLogger("test")
    device.status = collections.defaultdict(int, **status)
    return device.make_nice_status(device.status)


def test_unmapped_swing_mode_falls_back_to_auto():
    """The AC reports 0 (the commented-out STOP); HA rejects a bare integer."""
    assert nice_status(fixation_v=0)["fixation_v"] == "AUTO"


def test_mapped_swing_mode_is_left_alone():
    swing = ac_db.ac_db.STATIC.FIXATION.VERTICAL.SWING
    assert nice_status(fixation_v=swing)["fixation_v"] == "SWING"


def test_unmapped_fan_speed_falls_back_to_auto():
    """A speed the table does not name used to reach .title() as an int."""
    unmapped = 0b00000100  ##not one of LOW/MEDIUM/HIGH/AUTO/NONE
    assert nice_status(fanspeed=unmapped)["fanspeed"] == "AUTO"
    assert nice_status(fanspeed=unmapped)["fanspeed_homeassistant"] == "Auto"


def test_fan_speed_none_is_not_announced_to_home_assistant():
    """NONE is mapped, but "None" is not one of the fan_modes HA was given."""
    none = ac_db.ac_db.STATIC.FAN.NONE
    assert nice_status(fanspeed=none)["fanspeed_homeassistant"] == "Auto"


def test_mapped_fan_speed_is_left_alone():
    low = ac_db.ac_db.STATIC.FAN.LOW
    assert nice_status(fanspeed=low)["fanspeed"] == "LOW"
    assert nice_status(fanspeed=low)["fanspeed_homeassistant"] == "Low"


def test_mute_still_wins_over_the_fallback():
    """Mute zeroes the speed; the fallback must not swallow the Mute label."""
    status = nice_status(fanspeed=ac_db.ac_db.STATIC.FAN.NONE,
                         mute=ac_db.ac_db.STATIC.ONOFF.ON)
    assert status["fanspeed_homeassistant"] == "Mute"


def discovery_entry(device=None):
    ac = ac_to_mqtt.AcToMqtt({"mqtt_topic_prefix": "aircon/"})
    return ac.make_devices_array_from_devices({MAC: device or FakeDevice()})[MAC]


def test_discovery_payload_has_no_action_topic():
    ##action_topic pointed at a /set topic nothing publishes an hvac_action to.
    entry = discovery_entry()
    assert "action_topic" not in entry
    assert entry["temperature_unit"] == "C"


def test_unnamed_device_falls_back_to_its_mac():
    """This is the crash: the old code called .decode() on an already-str MAC."""
    entry = discovery_entry()
    assert entry["name"] == MAC
    assert entry["device"]["name"] == MAC


def test_named_device_keeps_its_name():
    device = FakeDevice()
    device.name = "Living Room AC"
    entry = discovery_entry(device)
    assert entry["name"] == "Living Room AC"
    assert entry["device"]["name"] == "Living Room AC"


def test_non_ascii_name_is_stripped_rather_than_fatal():
    device = FakeDevice()
    device.name = "Küche AC"
    entry = discovery_entry(device)
    ##ascii/ignore drops what it cannot encode; the point is it survives at all.
    assert entry["name"] == "Kche AC"
    assert entry["name"].isascii()


def test_name_that_is_entirely_non_ascii_falls_back_to_the_mac():
    """Stripping it to nothing would announce a nameless entity to HA."""
    device = FakeDevice()
    device.name = "Кондиционер"
    assert discovery_entry(device)["name"] == MAC


def test_self_discovered_unnamed_device_does_not_crash():
    """discover() sets name to the raw MAC bytearray when the unit reports none.

    bytearray has no .encode(), so this was the same abort-the-whole-
    announcement crash as the config path, reached the other way.
    """
    device = FakeDevice()
    device.name = bytearray.fromhex(MAC)
    assert discovery_entry(device)["name"] == MAC


class FakeClient:
    """Enough of a paho client to watch what stop() does, in order."""

    def __init__(self, publish_raises=False, published=True):
        self.calls = []
        self.publish_raises = publish_raises
        self.published = published

    def publish(self, topic, payload, qos=0, retain=False):
        self.calls.append(("publish", topic, payload, retain))
        if self.publish_raises:
            raise ValueError("invalid topic")
        client = self

        class Info:
            ##Faithful to paho: on timeout wait_for_publish() just returns, and
            ##only is_published() tells you whether anything actually went out.
            def wait_for_publish(self, timeout=None):
                client.calls.append(("waited",))

            def is_published(self):
                return client.published

        return Info()

    def disconnect(self):
        self.calls.append(("disconnect",))

    def loop_stop(self):
        self.calls.append(("loop_stop",))


def test_stop_says_goodbye_before_disconnecting():
    ac = ac_to_mqtt.AcToMqtt({"mqtt_topic_prefix": "aircon/"})
    ac._mqtt = FakeClient()
    ac.stop()
    ##Waited for the retained offline to actually go out, then shut the client
    ##down -- including the network thread connect_mqtt() started.
    assert ac._mqtt.calls == [
        ("publish", "aircon/LWT", "offline", True),
        ("waited",),
        ("disconnect",),
        ("loop_stop",),
    ]


def test_stop_still_disconnects_when_the_goodbye_fails():
    ac = ac_to_mqtt.AcToMqtt({"mqtt_topic_prefix": "aircon/"})
    ac._mqtt = FakeClient(publish_raises=True)
    ac.stop()
    assert ("disconnect",) in ac._mqtt.calls


def test_stop_warns_when_the_goodbye_times_out_unpublished(caplog):
    """wait_for_publish() returns quietly on timeout -- do not call that a win."""
    ac = ac_to_mqtt.AcToMqtt({"mqtt_topic_prefix": "aircon/"})
    ac._mqtt = FakeClient(published=False)
    with caplog.at_level(logging.WARNING):
        ac.stop()
    assert "offline status" in caplog.text
    assert ("disconnect",) in ac._mqtt.calls


def test_subscribe_callback_survives_the_mqttv5_signature():
    """Why _mqtt_on_subscribe takes *args: v5 appends a properties argument."""
    ac = ac_to_mqtt.AcToMqtt({"mqtt_topic_prefix": "aircon/"})
    ac._mqtt_on_subscribe(None, None, 1, [0])
    ac._mqtt_on_subscribe(None, None, 1, [0], object())


def test_config_without_client_id_gets_a_generated_one(tmp_path):
    config = tmp_path / "config.yml"
    config.write_text(
        "service:\n"
        "  daemon_mode: true\n"
        "  update_interval: 10\n"
        "  self_discovery: false\n"
        "mqtt:\n"
        "  host: localhost\n"
        "  topic_prefix: aircon/\n"
        "devices:\n"
        "  - name: ac\n"
        "    ip: 10.0.0.1\n"
        "    port: 80\n"
        "    mac: %s\n" % MAC
    )
    ##Used to raise KeyError instead of falling through to the generated id.
    assert monitor.read_config(str(config))["mqtt_client_id"].startswith(
        "broadlink_to_mqtt-"
    )
