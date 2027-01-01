"""Micro-inverters (device type 15) in a real Home Assistant instance, with a fake cloud."""
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

import custom_components  # noqa: E402
from homeassistant.helpers import device_registry as dr, entity_registry as er  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed  # noqa: E402

# The test helper ships its own custom_components package: add this repository's folder to it.
custom_components.__path__ = [*custom_components.__path__, str(Path(__file__).parent.parent / "custom_components")]

DOMAIN = "tsun_smart_unofficial"
API = f"custom_components.{DOMAIN}.TsunSmartApi"
SCREEN = {
    "SN1": "SECRET-SERIAL", "P_r1": "800", "SWv1": "V5.0.11", "DV1": "31.80", "DV2": "31.80", "DC1": "2.33",
    "DC2": "2.29", "DP1": "74.30", "DP2": "73.10", "AV1": "244.10", "AC1": "0.57", "APo_t1": "141.50",
    "Et_ge0": "2804.91", "Etdy_ge0": "0.80", "AF1": "49.98", "C_P_G_Pv1": "1414.79", "C_P_G_Pv2": "1390.12",
    "D_P_G_Pv1": "0.40", "D_P_G_Pv2": "0.40", "TEMP_1": "25",
}


class Cloud:
    """Mutable fake of the TSUN cloud."""

    def __init__(self):
        self.flow = {"generationPower": 141.5, "generationValue": 0.8, "generationUploadTotal": 2804.91,
                     "networkStatus": "NORMAL", "lastUpdateTime": 1798716300}
        self.screen = dict(SCREEN)
        self.devices = [self.inverter(7), {"deviceType": 18, "deviceId": 6, "deviceStatus": 1}]

    @staticmethod
    def inverter(device_id, status=1):
        return {"deviceType": 15, "deviceId": device_id, "deviceStatus": status, "generationPower": 141.5,
                "generationToday": 0.8, "collectionTime": 1798716300}


@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations):
    yield


@pytest.fixture
def cloud():
    fake = Cloud()

    async def stations(self):
        return [{"id": 1, "name": "Roof"}]

    async def current_flow(self, sid):
        return fake.flow

    async def devices(self, sid):
        return fake.devices

    async def device_data(self, sid, did):
        return {"paramCategoryList": [{"fieldList": [{"storageName": k, "value": v} for k, v in fake.screen.items()]}]}

    async def logger_info(self, did):
        return [{"signalIntensity": 3}]

    with patch.multiple(API, stations=stations, current_flow=current_flow, devices=devices,
                        device_data=device_data, logger_info=logger_info):
        yield fake


async def setup(hass):
    entry = MockConfigEntry(domain=DOMAIN, version=1, minor_version=2, data={"username": "a@b.c", "password_hash": "x"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def find_device(hass, entry, ident):
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return next(d for d in devices if (DOMAIN, ident) in d.identifiers)


async def refresh(hass, entry):
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


def value(hass, key):
    platform = "binary_sensor" if key.startswith("online") else "sensor"
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{DOMAIN}_1_{key}")
    return hass.states.get(entity_id).state if entity_id else None


async def test_inverter_gets_its_own_device_and_values(hass, cloud):
    entry = await setup(hass)
    device = find_device(hass, entry, "1_dev7")
    assert (device.name, device.model, device.sw_version) == ("TSUN Roof inverter 1", "Micro-inverter 800 W", "V5.0.11")
    expected = {"inverter_power": 141.5, "inverter_today": 0.8, "dev_et_ge0": 2804.91, "dev_av1": 244.1, "dev_ac1": 0.57,
                "dev_af1": 49.98, "dev_temp_1": 25, "dev_dp1": 74.3, "dev_dp2": 73.1, "dev_dv2": 31.8, "dev_dc1": 2.33,
                "dev_d_p_g_pv1": 0.4, "dev_c_p_g_pv2": 1390.12}
    assert {k: float(value(hass, f"{k}_dev7")) for k in expected} == expected
    assert value(hass, "online_dev7") == "on"
    assert value(hass, "dev_dp3_dev7") is None
    names = {s.attributes["friendly_name"]: s for s in hass.states.async_all("sensor")}
    total = names["TSUN Roof inverter 1 PV2 energy total"]
    assert (total.attributes["unit_of_measurement"], total.attributes["state_class"]) == ("kWh", "total_increasing")
    assert "SECRET" not in str(entry.runtime_data.data)


async def test_no_battery_sensors_without_a_battery(hass, cloud):
    await setup(hass)
    assert value(hass, "pv_power") == "141.5" and value(hass, "pv_total") == "2804.91"
    assert [value(hass, k) for k in ("soc", "battery_power", "charge_total", "remaining_energy")] == [None] * 4


async def test_battery_plant_keeps_its_sensors(hass, cloud):
    cloud.devices = [{"deviceType": 3, "deviceId": 9, "batteries": []}]
    cloud.flow["batterySoc"] = 55
    cloud.screen = {"BAT_V": "41.9"}
    entry = await setup(hass)
    assert value(hass, "soc") == "55" and value(hass, "dev_bat_v") == "41.9"
    # A battery missing from the cloud list for a while must not lose its sensors.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))  # the known battery is saved after 10 s
    await hass.async_block_till_done()
    cloud.devices = []
    await refresh(hass, entry)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert value(hass, "soc") == "55"


async def test_offline_inverter_keeps_energy_but_drops_live_values(hass, cloud):
    entry = await setup(hass)
    cloud.devices = [cloud.inverter(7, status=3)]
    await refresh(hass, entry)
    assert value(hass, "online_dev7") == "off"
    assert [value(hass, f"{k}_dev7") for k in ("dev_dp1", "dev_temp_1")] == ["unknown"] * 2
    # The cloud still reports 141.5 W for both, but without sun there is no power.
    assert [float(value(hass, k)) for k in ("inverter_power_dev7", "pv_power")] == [0, 0]
    assert (value(hass, "dev_et_ge0_dev7"), value(hass, "inverter_today_dev7")) == ("2804.91", "0.8")


async def test_plant_power_stays_while_one_inverter_is_online(hass, cloud):
    cloud.devices = [cloud.inverter(7, status=3), cloud.inverter(8)]
    await setup(hass)
    assert [float(value(hass, k)) for k in ("inverter_power_dev7", "inverter_power_dev8", "pv_power")] == [0, 141.5, 141.5]


async def test_lifetime_counter_of_zero_is_ignored(hass, cloud):
    entry = await setup(hass)
    cloud.screen["Et_ge0"] = "0.00"
    await refresh(hass, entry)
    assert value(hass, "dev_et_ge0_dev7") == "unknown"


async def test_fields_and_inverters_that_appear_later_are_added(hass, cloud):
    cloud.screen = {}
    entry = await setup(hass)
    assert value(hass, "dev_dp1_dev7") is None and value(hass, "inverter_power_dev7") == "141.5"
    cloud.screen = dict(SCREEN)
    await refresh(hass, entry)
    assert value(hass, "dev_dp1_dev7") == "74.3"
    cloud.devices = [cloud.inverter(8), cloud.inverter(7)]
    await refresh(hass, entry)
    assert value(hass, "inverter_power_dev8") == "141.5"
    assert find_device(hass, entry, "1_dev8").name == "TSUN Roof inverter 2"


async def test_diagnostics_hide_ids(hass, cloud):
    from custom_components.tsun_smart_unofficial.diagnostics import async_get_config_entry_diagnostics

    entry = await setup(hass)
    parsed = (await async_get_config_entry_diagnostics(hass, entry))["parsed"]["station_1"]
    assert parsed["inverters"][0]["device_id"] == "**REDACTED**"
