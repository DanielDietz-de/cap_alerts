"""Development relocation must never echo raw coordinates to stdout."""

from __future__ import annotations

from unittest.mock import Mock

from scripts import dev_relocate


def test_dev_relocation_withholds_coordinates_from_output(monkeypatch, capsys):
    """The requested coordinates reach only the mock dev HA calls, not logs."""
    latitude, longitude = 48.123456, 11.654321
    client = Mock()
    client.state.return_value = {"state": "synthetic"}
    client.all_states.return_value = []
    factory = Mock(return_value=client)
    monkeypatch.setattr(dev_relocate, "HAClient", factory)
    monkeypatch.setenv("HA_TOKEN", "synthetic-test-credential")
    monkeypatch.setattr(
        dev_relocate.sys,
        "argv",
        [
            "dev_relocate.py",
            str(latitude),
            str(longitude),
            "--confirm-dev",
            "--geocode-wait",
            "0",
            "--poll-wait",
            "0",
        ],
    )

    assert dev_relocate.main() == 0
    client.call.assert_any_call(
        "homeassistant", "set_location", {"latitude": latitude, "longitude": longitude}
    )
    client.set_state.assert_called_once_with(
        "device_tracker.test_phone",
        "not_home",
        {"latitude": latitude, "longitude": longitude, "source_type": "gps"},
    )
    captured = capsys.readouterr()
    assert "coordinates withheld" in captured.out
    for secret in (str(latitude), str(longitude), "synthetic-test-credential"):
        assert secret not in captured.out
        assert secret not in captured.err
