"""Parsers checked against packets captured from a YESOUL W2PRO."""

from treadmill import ftms
from treadmill.ftms import SpeedRange, TrainingStatus, TreadmillData


def test_speed_range_from_device():
    rng = SpeedRange.parse(bytes.fromhex("320062020a00"))
    assert rng == SpeedRange(minimum=0.5, maximum=6.1, increment=0.1)


def test_treadmill_data_idle():
    data = TreadmillData.parse(bytes.fromhex("8624000000000000000000ffffff0000000000"))
    assert data.speed == 0.0
    assert data.average_speed == 0.0
    assert data.distance == 0
    assert data.elapsed_time == 0
    assert data.energy_total == 0
    assert data.energy_per_hour == 0xFFFF  # "not available" marker from the device
    assert data.heart_rate is None
    assert data.inclination is None


def test_treadmill_data_running():
    data = TreadmillData.parse(bytes.fromhex("8624960044000700000000ffffff2800000000"))
    assert data.speed == 1.5
    assert data.average_speed == 0.68
    assert data.distance == 7
    assert data.elapsed_time == 40


def test_treadmill_data_with_incline_and_heart_rate():
    # flags: speed present, inclination (bit3), heart rate (bit8)
    flags = (1 << 3) | (1 << 8)
    payload = flags.to_bytes(2, "little") + (450).to_bytes(2, "little")
    payload += (25).to_bytes(2, "little", signed=True) + (14).to_bytes(2, "little", signed=True)
    payload += bytes([120])
    data = TreadmillData.parse(payload)
    assert data.speed == 4.5
    assert data.inclination == 2.5
    assert data.ramp_angle == 1.4
    assert data.heart_rate == 120


def test_encode_speed():
    assert ftms.encode_speed(6.0) == bytes.fromhex("5802")
    assert ftms.encode_speed(0.5) == bytes.fromhex("3200")


def test_training_status():
    assert ftms.parse_training_status(bytes.fromhex("010d")) is TrainingStatus.MANUAL_MODE
    assert ftms.parse_training_status(bytes.fromhex("0101")) is TrainingStatus.IDLE
    assert ftms.parse_training_status(bytes.fromhex("01")) is None
    assert ftms.parse_training_status(bytes.fromhex("01ee")) is TrainingStatus.OTHER


def test_describe_machine_status():
    assert ftms.describe_machine_status(bytes.fromhex("056400")) == "started or resumed by user"
    assert ftms.describe_machine_status(bytes.fromhex("069600")) == "target speed changed to 1.5 km/h"
    assert ftms.describe_machine_status(bytes.fromhex("0302")) == "paused by user"
    assert ftms.describe_machine_status(bytes.fromhex("04")) == "stopped by safety key"
    assert ftms.describe_machine_status(bytes.fromhex("01")) == "status 0x01 "
