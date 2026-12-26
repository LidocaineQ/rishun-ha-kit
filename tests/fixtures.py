"""100% synthetic, privacy-safe MintGW602M fixtures across 3 apartment floorplans."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

SYNTHETIC_MAC_A = "020000AABBCC"
SYNTHETIC_MAC_B = "020000112233"
GATEWAY_MODEL = "MINT_GW_602M"
PHONE_NUM = "1008610086"


def _channel(
    cname: str,
    cid: str | None,
    ccmdid: str | None,
    *,
    branchtype: str = "lamp",
    subtype: str = "mix_switch",
    dtype: str | None = None,
    functions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "cname": cname,
        "branchtype": branchtype,
        "subtype": subtype,
        "functions": functions
        if functions is not None
        else [{"action": "open"}, {"action": "close"}, {"action": "getstatus"}],
    }
    if cid is not None:
        item["cid"] = cid
    if ccmdid is not None:
        item["ccmdid"] = ccmdid
    if dtype is not None:
        item["dtype"] = dtype
    return item


def make_minimal_2br_initial(gateway_mac: str = SYNTHETIC_MAC_A) -> dict[str, Any]:
    """Minimal 2-bedroom floorplan: lights + 2 ACs only (no sensors, no fresh air, no curtains)."""
    return deepcopy(
        {
            "command": "initial",
            "result": "success",
            "returnCode": "4",
            "UsrDataSN": "1700000000001",
            "rootJson": {
                "glocation": "",
                "syncCode": "0000000001",
                "gatewayMac": gateway_mac,
                "project_cert": "EXAMPLE_PROJECT_CERT_01",
                "model": GATEWAY_MODEL,
                "rooms": [
                    {
                        "rname": "客厅",
                        "rid": "0001",
                        "rdevices": [
                            {
                                "dname": "device",
                                "did": "0201010A",
                                "dmac": "00010000000000010A01",
                                "dtype": "lamp",
                                "channel": [
                                    _channel("主灯", "01", "00010201010A01"),
                                    _channel("射灯", "02", "00010201010A02"),
                                ],
                            },
                            {
                                "dname": "device",
                                "did": "0D010700",
                                "dtype": "cool",
                                "channel": [
                                    _channel("空调", "01", "00010D01070001", branchtype="cool", subtype="hvac")
                                ],
                            },
                        ],
                    },
                    {
                        "rname": "主卧",
                        "rid": "0002",
                        "rdevices": [
                            {
                                "dname": "device",
                                "did": "0501010A",
                                "dtype": "lamp",
                                "channel": [_channel("主灯", "01", "00020501010A01")],
                            },
                            {
                                "dname": "device",
                                "did": "0E010700",
                                "dtype": "cool",
                                "channel": [
                                    _channel("空调", "01", "00020E01070001", branchtype="cool", subtype="hvac")
                                ],
                            },
                        ],
                    },
                ],
            },
        }
    )


def make_full_4br_initial(gateway_mac: str = SYNTHETIC_MAC_A) -> dict[str, Any]:
    """Full 4-bedroom floorplan: shared dual-control DID, curtain, electric window, 5-in-1, nodes, ACs, fair."""
    return deepcopy(
        {
            "command": "initial",
            "result": "success",
            "returnCode": "4",
            "UsrDataSN": "1700000000002",
            "rootJson": {
                "glocation": "",
                "syncCode": "0000000002",
                "gatewayMac": gateway_mac,
                "project_cert": "EXAMPLE_PROJECT_CERT_02",
                "model": GATEWAY_MODEL,
                "rooms": [
                    {
                        "rname": "客厅",
                        "rid": "0001",
                        "rdevices": [
                            {
                                "dname": "device",
                                "did": "0301010A",
                                "dmac": "00010000000000010A02",
                                "dtype": "lamp",
                                "channel": [_channel("客厅主灯", "05", "00010301010A05")],
                            },
                            {
                                "dname": "device",
                                "did": "0A010200",
                                "dtype": "curtain",
                                "channel": [
                                    _channel("窗帘", "01", "00010A01020001", branchtype="curtain", subtype="o&c_motor"),
                                    _channel("窗纱", "02", "00010A01020002", branchtype="curtain", subtype="o&c_motor"),
                                ],
                            },
                            {
                                "dname": "device",
                                "did": "0B01F105",
                                "dtypeid": "F105",
                                "dtype": "sensor",
                                "channel": [
                                    _channel("HCHO", "03", "00010B01051B03", branchtype="sensor", subtype="hcho"),
                                    _channel("TEMP", "04", "00010B01050204", branchtype="sensor", subtype="temp"),
                                    _channel("WET", "05", "00010B01050305", branchtype="sensor", subtype="wet"),
                                    _channel("PM2.5", "01", "00010B01050601", branchtype="sensor", subtype="pm2_5"),
                                    _channel("CO2", "02", "00010B01050702", branchtype="sensor", subtype="co2"),
                                ],
                            },
                            {
                                "dname": "device",
                                "did": "0C01F200",
                                "dtype": "node",
                                "channel": [
                                    _channel("燃气报警", "01", "00010C01F20001", branchtype="node", subtype="dnode"),
                                    _channel("玄关红外", "05", "00010C01F20005", branchtype="node", subtype="dnode"),
                                ],
                            },
                            {
                                "dname": "device",
                                "did": "0D010700",
                                "dtype": "cool",
                                "channel": [
                                    _channel("空调", "01", "00010D01070001", branchtype="cool", subtype="hvac")
                                ],
                            },
                            {
                                "dname": "device",
                                "did": "0E011300",
                                "dtype": "fair",
                                "channel": [
                                    _channel("新风", "01", "00010E01130001", branchtype="fair", subtype="fair")
                                ],
                            },
                            {
                                "dname": "device",
                                "did": "01010C00",
                                "dtype": "logic",
                                "channel": [
                                    _channel("回家", "01", "000101010C0001", branchtype="logic", subtype="lmodule")
                                ],
                            },
                        ],
                    },
                    {
                        "rname": "餐厅",
                        "rid": "0002",
                        "rdevices": [
                            {
                                "dname": "device",
                                "did": "0301010A",
                                "dtype": "lamp",
                                "channel": [_channel("餐厅主灯", "06", "00020301010A06")],
                            }
                        ],
                    },
                    {
                        "rname": "主卧",
                        "rid": "0003",
                        "rdevices": [
                            {
                                "dname": "device",
                                "did": "0501010A",
                                "dtype": "lamp",
                                "channel": [
                                    _channel("主灯", "01", "00030501010A01"),
                                    _channel("射灯", "03", "00030501010A03"),
                                ],
                            },
                            {
                                "dname": "device",
                                "did": "14010700",
                                "dtype": "cool",
                                "channel": [
                                    _channel("空调", "01", "00031401070001", branchtype="cool", subtype="hvac")
                                ],
                            },
                        ],
                    },
                    {
                        "rname": "客卫",
                        "rid": "0004",
                        "rdevices": [
                            {
                                "dname": "device",
                                "did": "0301010A",
                                "dtype": "lamp",
                                "channel": [
                                    _channel("射灯", "01", "00040301010A01"),
                                    _channel("过道射灯", "02", "00040301010A02"),
                                ],
                            }
                        ],
                    },
                    {
                        "rname": "厨房",
                        "rid": "0008",
                        "rdevices": [
                            {
                                "dname": "device",
                                "did": "10010200",
                                "dtype": "curtain",
                                "channel": [
                                    _channel("电推窗", "01", "00081001020001", branchtype="curtain", subtype="o&c_motor")
                                ],
                            }
                        ],
                    },
                ],
            },
        }
    )


def make_edge_case_3br_initial(gateway_mac: str = SYNTHETIC_MAC_B) -> dict[str, Any]:
    """Edge-case floorplan testing missing CID, duplicate key conflict, branchtype lamp, unknown dtype, temp-only sensor."""
    return deepcopy(
        {
            "command": "initial",
            "result": "success",
            "returnCode": "4",
            "UsrDataSN": "1700000000003",
            "rootJson": {
                "gatewayMac": gateway_mac,
                "model": GATEWAY_MODEL,
                "rooms": [
                    {
                        "rname": "客厅",
                        "rid": "0001",
                        "rdevices": [
                            {
                                "dname": "mix",
                                "did": "2001010A",
                                "dtype": "mix_switch",
                                "channel": [
                                    _channel("主灯", "01", "00012001010A01", branchtype="lamp", dtype="mix_switch"),
                                    # Missing both cid and ccmdid -> MUST be isolated as MISSING_CID
                                    _channel("异常灯", None, None, branchtype="lamp"),
                                ],
                            },
                            {
                                "dname": "dup_dev",
                                "did": "2101010A",
                                "dtype": "lamp",
                                "channel": [_channel("灯A", "01", "00012101010A01")],
                            },
                            {
                                "dname": "weird",
                                "did": "22019999",
                                "dtype": "mystery_appliance",
                                "channel": [_channel("未知设备", "01", "00012201999901", branchtype="mystery_appliance")],
                            },
                            {
                                "dname": "temp_only",
                                "did": "2301F101",
                                "dtype": "sensor",
                                "channel": [
                                    _channel("TEMP", "01", "00012301F10101", branchtype="sensor", subtype="temp")
                                ],
                            },
                        ],
                    },
                    {
                        "rname": "次卧",
                        "rid": "0002",
                        "rdevices": [
                            {
                                "dname": "dup_dev_conflict",
                                "did": "2101010A",
                                "dtype": "lamp",
                                "channel": [_channel("灯B", "01", "00022101010A01")],
                            }
                        ],
                    },
                ],
            },
        }
    )


def make_scenes_message(gateway_mac: str = SYNTHETIC_MAC_A) -> dict[str, Any]:
    return {
        "sourceId": "f9fef9",
        "destinationId": "fafefd",
        "gatewayMac": gateway_mac,
        "returnCode": "6",
        "UsrDataSN": "1700000000010",
        "report": [
            {"sceneId": "1", "sceneName": "Back_Home", "enable": "2"},
            {"sceneId": "2", "sceneName": "Leave_Home", "enable": "2"},
            {"sceneId": "3", "sceneName": "Sleep", "enable": "1"},
        ],
    }


def make_getallstatus_message(gateway_mac: str = SYNTHETIC_MAC_A) -> dict[str, Any]:
    return {
        "destinationId": "000000",
        "gatewayMac": gateway_mac,
        "UsrDataSN": "1700000000020",
        "returnCode": "5",
        "devices": [
            {
                "sourceId": "0301010A",
                "report": [
                    {"cid": "05", "action": "open"},
                    {"cid": "06", "action": "close"},
                    {"cid": "02", "action": "open"},
                ],
            },
            {
                "sourceId": "0A010200",
                "report": [{"cid": "01", "action": "open"}, {"cid": "02", "action": "close"}],
            },
            {
                "sourceId": "10010200",
                "report": [{"cid": "01", "action": "close"}],
            },
            {
                "sourceId": "0D010700",
                "report": [
                    {"cid": "01", "action": "open", "mode": "0", "speed": "6", "temp": "25", "CurrentTemperature": "22.5"}
                ],
            },
            {
                "sourceId": "14010700",
                "report": [{"cid": "01", "action": "close", "mode": "0", "speed": "6", "temp": "26"}],
            },
            {
                "sourceId": "0E011300",
                "report": [{"cid": "01", "action": "open", "speed": "1"}],
            },
            {
                "sourceId": "0C01F200",
                "report": [{"cid": "01", "action": "close"}],
            },
            {
                "sourceId": "0B01F105",
                "report": [
                    {"cid": "03", "key": "HCHO", "datavalue": "0.020000"},
                    {"cid": "04", "key": "CurrentTemperature", "datavalue": "24.5"},
                ],
            },
        ],
    }
