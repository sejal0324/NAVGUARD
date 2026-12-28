import json
import math
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import mission_runner as mr


class FakeClock:
    """Thread-safe monotonic clock mock supporting deterministic progression."""

    def __init__(self, initial: float = 100.0, step_on_call: float = 0.0) -> None:
        self.now = initial
        self.step_on_call = step_on_call

    def __call__(self) -> float:
        self.now += self.step_on_call
        return self.now

    def advance(self, delta: float) -> None:
        self.now += delta


class FakeMavInterface:
    def __init__(self, owner: "FakeMavlinkConnection") -> None:
        self.owner = owner

    def heartbeat_send(self, mav_type, autopilot, base_mode, custom_mode, system_status) -> None:
        self.owner.sent_gcs_heartbeats.append(
            {
                "type": mav_type,
                "autopilot": autopilot,
                "base_mode": base_mode,
                "custom_mode": custom_mode,
                "system_status": system_status,
                "t": self.owner.clock(),
            }
        )

    def mission_clear_all_send(self, target_sys, target_comp, mission_type=0) -> None:
        self.owner.sent_messages.append(("MISSION_CLEAR_ALL", target_sys, target_comp, mission_type))
        if self.owner.on_mission_clear is not None:
            self.owner.on_mission_clear(self.owner)

    def mission_count_send(self, target_sys, target_comp, count, mission_type=0) -> None:
        self.owner.sent_messages.append(("MISSION_COUNT", target_sys, target_comp, count, mission_type))
        if self.owner.on_mission_count is not None:
            self.owner.on_mission_count(self.owner, count)

    def mission_item_int_send(
        self,
        target_sys,
        target_comp,
        seq,
        frame,
        command,
        current,
        autocontinue,
        param1,
        param2,
        param3,
        param4,
        x,
        y,
        z,
        mission_type=0,
    ) -> None:
        self.owner.uploaded_items.append(
            {
                "seq": seq,
                "frame": frame,
                "command": command,
                "param1": param1,
                "param2": param2,
                "param3": param3,
                "param4": param4,
                "x": x,
                "y": y,
                "z": z,
            }
        )
        if self.owner.on_mission_item is not None:
            self.owner.on_mission_item(self.owner, seq)

    def command_long_send(
        self,
        target_sys,
        target_comp,
        command,
        confirmation,
        p1,
        p2,
        p3,
        p4,
        p5,
        p6,
        p7,
    ) -> None:
        self.owner.sent_commands.append((command, (p1, p2, p3, p4, p5, p6, p7)))
        if self.owner.on_command_long is not None:
            self.owner.on_command_long(self.owner, command, (p1, p2, p3, p4, p5, p6, p7))


class FakeMavlinkConnection:
    def __init__(self, clock, incoming_script: list[object] | None = None) -> None:
        self.clock = clock
        self.target_system = 1
        self.target_component = 1
        self.mav = FakeMavInterface(self)
        self.inbox: list[object] = list(incoming_script or [])
        self.sent_gcs_heartbeats: list[dict[str, object]] = []
        self.sent_messages: list[tuple[object, ...]] = []
        self.uploaded_items: list[dict[str, object]] = []
        self.sent_commands: list[tuple[int, tuple[float, ...]]] = []
        self.closed = False
        self.on_mission_clear = None
        self.on_mission_count = None
        self.on_mission_item = None
        self.on_command_long = None

    def recv_match(self, type=None, blocking=False, timeout=0.0):
        if self.inbox:
            item = self.inbox.pop(0)
            if callable(item):
                return item(self)
            return item
        if blocking and timeout > 0 and hasattr(self.clock, "advance"):
            self.clock.advance(timeout)
        elif blocking and timeout > 0:
            time.sleep(min(0.02, timeout))
        return None

    def close(self) -> None:
        self.closed = True


def _msg(msg_type: str, *, src_sys: int = 1, src_comp: int = 1, **fields):
    ns = SimpleNamespace(**fields)
    ns.get_type = lambda: msg_type
    ns.get_srcSystem = lambda: src_sys
    ns.get_srcComponent = lambda: src_comp
    return ns


def _px4_custom_mode(main: int, sub: int = 0) -> int:
    return (sub << 24) | (main << 16)


def _preflight_messages(
    *,
    armed: bool = False,
    landed_state: int = 1,
    fix_type: int = 3,
    sats: int = 10,
    eph: int = 75,
    h_acc: int | None = 900,
    prearm_ok: bool = True,
    est_ratio: float = 0.02,
    include_home: bool = True,
) -> list[object]:
    base_mode = 29 | (mr.SAFETY_ARMED_FLAG if armed else 0)
    health = 1126222143 | (mr.PREARM_CHECK_BIT if prearm_ok else 0)
    gps_fields: dict[str, object] = {
        "fix_type": fix_type,
        "satellites_visible": sats,
        "eph": eph,
    }
    if h_acc is not None:
        gps_fields["h_acc"] = h_acc

    msgs = [
        _msg(
            "HEARTBEAT",
            autopilot=mr.MAV.MAV_AUTOPILOT_PX4,
            base_mode=base_mode,
            custom_mode=_px4_custom_mode(mr.PX4_CUSTOM_MAIN_MODE_AUTO, mr.PX4_CUSTOM_SUB_MODE_AUTO_LOITER),
            system_status=4 if armed else 3,
        ),
        _msg("EXTENDED_SYS_STATE", landed_state=landed_state),
        _msg("GPS_RAW_INT", **gps_fields),
        _msg("SYS_STATUS", onboard_control_sensors_health=health),
        _msg(
            "ESTIMATOR_STATUS",
            vel_ratio=est_ratio,
            pos_horiz_ratio=est_ratio,
            pos_vert_ratio=est_ratio,
            mag_ratio=est_ratio,
        ),
    ]
    if include_home:
        msgs.append(
            _msg("HOME_POSITION", latitude=473979711, longitude=85461637, altitude=488000)
        )
    return msgs


def _wire_valid_upload(conn: FakeMavlinkConnection, expected_items: int) -> None:
    conn.on_mission_clear = lambda c: c.inbox.append(_msg("MISSION_ACK", type=0, mission_type=0))
    conn.on_mission_count = lambda c, _n: c.inbox.append(_msg("MISSION_REQUEST_INT", seq=0, mission_type=0))

    def _on_item(c: FakeMavlinkConnection, seq: int) -> None:
        if seq + 1 < expected_items:
            c.inbox.append(_msg("MISSION_REQUEST_INT", seq=seq + 1, mission_type=0))
        else:
            c.inbox.append(_msg("MISSION_ACK", type=0, mission_type=0))
            idle_mode = _px4_custom_mode(mr.PX4_CUSTOM_MAIN_MODE_AUTO, mr.PX4_CUSTOM_SUB_MODE_AUTO_LOITER)
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=idle_mode, system_status=3))

    conn.on_mission_item = _on_item


def test_dry_run_mode_builds_verified_px4_mission_and_blocks_existing_meta(tmp_path: Path):
    meta_file = tmp_path / "run01.meta.json"
    result = mr.run_mission_workflow(
        run_id="baseline_normal_run01_test",
        mode="dry-run",
        meta_output_path=str(meta_file),
        connection_factory=lambda _: pytest.fail("dry-run must not open MAVLink connection"),
    )
    assert result["status"] == "DRY_RUN"
    assert meta_file.exists()
    assert result["mission_item_count"] == 20
    items = result["mission_items"]
    assert items[0]["command"] == mr.MAV.MAV_CMD_NAV_TAKEOFF
    assert items[0]["alt_rel_m"] == 15.0
    assert items[0]["param1"] is None
    assert items[-1]["command"] == mr.MAV.MAV_CMD_NAV_LAND
    assert items[-1]["alt_rel_m"] == 0.0

    # Upfront overwrite guard fails before connecting when meta_output_path already exists.
    with pytest.raises(mr.MissionRunnerError, match="overwrite"):
        mr.run_mission_workflow(
            run_id="baseline_normal_run01_test",
            mode="execute",
            meta_output_path=str(meta_file),
            connection_factory=lambda _: pytest.fail("must fail before connecting"),
        )


def test_preflight_only_verifies_all_gates_without_upload_or_arm():
    clock = FakeClock()
    conn = FakeMavlinkConnection(clock, _preflight_messages())

    res = mr.run_mission_workflow(
        run_id="preflight_check_test",
        mode="preflight-only",
        connection_factory=lambda _: conn,
    )
    assert res["status"] == "PREFLIGHT_OK"
    assert all(res["preflight_checks"].values())
    assert len(conn.sent_gcs_heartbeats) >= 1
    assert conn.sent_messages == []
    assert conn.sent_commands == []
    assert conn.closed is True


@pytest.mark.parametrize(
    "bad_kwargs,expected_fragment",
    [
        ({"prearm_ok": False}, "PREARM_CHECK"),
        ({"fix_type": 1}, "GPS gate failed"),
        ({"sats": 4}, "GPS gate failed"),
        ({"eph": 65535}, "GPS gate failed"),
        ({"h_acc": None}, "GPS gate failed"),
        ({"est_ratio": 0.9}, "ESTIMATOR_STATUS"),
        ({"include_home": False}, "HOME_POSITION"),
        ({"armed": True}, "disarmed and on ground"),
        ({"landed_state": 2}, "disarmed and on ground"),
    ],
)
def test_preflight_rejections_including_missing_hdop_and_h_acc(bad_kwargs, expected_fragment, tmp_path: Path):
    clock = FakeClock(step_on_call=0.2)
    conn = FakeMavlinkConnection(clock, _preflight_messages(**bad_kwargs))
    meta_out = tmp_path / "bad_preflight.meta.json"

    with pytest.raises(mr.PreflightCheckError, match=expected_fragment):
        mr.run_mission_workflow(
            run_id="bad_preflight",
            mode="execute",
            meta_output_path=str(meta_out),
            safety=mr.SafetyConfig(preflight_wait_s=1.5),
            connection_factory=lambda _: conn,
            confirm_callback=lambda _: True,
            clock=clock,
            sleeper=lambda _: None,
        )
    assert conn.sent_messages == []
    assert conn.sent_commands == []
    saved = json.loads(meta_out.read_text(encoding="utf-8"))
    assert saved["status"] == "PREFLIGHT_FAILED"


def test_stale_acks_wrong_source_and_wrong_mission_type_ignored():
    clock = FakeClock(step_on_call=0.05)
    # Queued stale ACK + cross-system ACK + wrong mission_type ACK prior to clear/count
    conn = FakeMavlinkConnection(
        clock,
        [
            _msg("MISSION_ACK", src_sys=1, type=5, mission_type=0),  # stale pre-existing ACK
            _msg("COMMAND_ACK", src_sys=2, command=400, result=2),    # wrong system
        ],
    )
    state = mr.VehicleStateTracker(target_system=1, target_component=1)
    gcs_tx = mr.GcsHeartbeatTransmitter(conn, clock=clock)
    home = mr.HomeReference(47.397971, 8.546164, 488.0)
    items = mr.build_normal_box_mission(home, mr.MissionProfileConfig(laps=1))

    def _on_clear(c):
        # Noise from wrong system & fence mission_type must be ignored before real clear ACK.
        c.inbox.append(_msg("MISSION_ACK", src_sys=2, type=1, mission_type=0))
        c.inbox.append(_msg("MISSION_ACK", src_sys=1, type=1, mission_type=1))
        c.inbox.append(_msg("MISSION_ACK", src_sys=1, type=0, mission_type=0))

    conn.on_mission_clear = _on_clear
    conn.on_mission_count = lambda c, _n: c.inbox.extend([
        _msg("MISSION_REQUEST_INT", src_sys=2, seq=99, mission_type=0),
        _msg("MISSION_REQUEST_INT", src_sys=1, seq=0, mission_type=1),
        _msg("MISSION_REQUEST_INT", src_sys=1, seq=0, mission_type=0),
    ])

    def _next_req(c, seq):
        if seq + 1 < len(items):
            c.inbox.append(_msg("MISSION_REQUEST_INT", src_sys=1, seq=seq + 1, mission_type=0))
        else:
            c.inbox.append(_msg("MISSION_ACK", src_sys=1, type=0, mission_type=0))

    conn.on_mission_item = _next_req
    mr.upload_mission_int(conn, state, gcs_tx, items, mr.SafetyConfig(), clock=clock)
    assert len(conn.uploaded_items) == len(items)

    # Stale COMMAND_ACK in buffer must be drained and wrong-system ACK ignored.
    conn.inbox.append(_msg("COMMAND_ACK", src_sys=1, command=mr.MAV.MAV_CMD_MISSION_START, result=2))
    conn.on_command_long = lambda c, cmd, _p: c.inbox.extend([
        _msg("COMMAND_ACK", src_sys=2, command=cmd, result=4),
        _msg("COMMAND_ACK", src_sys=1, command=cmd, result=0),
    ])
    ack = mr.send_command_and_wait_ack(
        conn, state, gcs_tx, mr.MAV.MAV_CMD_MISSION_START, (0.0,) * 7, 2.0, clock=clock
    )
    assert ack == 0


def test_slow_operator_confirmation_keeps_heartbeats_alive_and_drains_high_rate_queue(tmp_path: Path):
    # Real time clock tests genuine concurrent heartbeat continuity during slow confirmation.
    conn = FakeMavlinkConnection(time.monotonic, _preflight_messages())
    _wire_valid_upload(conn, expected_items=8)

    # Queue 400 high-rate messages + fresh HEARTBEAT behind them during operator wait.
    def _slow_confirm(_prompt: str) -> bool:
        for idx in range(400):
            conn.inbox.append(_msg("GLOBAL_POSITION_INT", lat=473979711, lon=85461637, relative_alt=idx))
        idle_mode = _px4_custom_mode(mr.PX4_CUSTOM_MAIN_MODE_AUTO, mr.PX4_CUSTOM_SUB_MODE_AUTO_LOITER)
        conn.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=idle_mode, system_status=3))
        time.sleep(0.35)
        return True

    def _on_cmd(c, cmd, _p):
        if cmd == mr.MAV.MAV_CMD_MISSION_START:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
        elif cmd == mr.MAV.MAV_CMD_COMPONENT_ARM_DISARM:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            mission_mode = _px4_custom_mode(mr.PX4_CUSTOM_MAIN_MODE_AUTO, mr.PX4_CUSTOM_SUB_MODE_AUTO_MISSION)
            armed_flag = 29 | mr.SAFETY_ARMED_FLAG
            c.inbox.extend([
                _msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=mission_mode, system_status=4),
                _msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_IN_AIR),
                # Drop MISSION_ITEM_REACHED deliberately to verify fallback via MISSION_CURRENT == 7 (land item)
                _msg("MISSION_CURRENT", seq=7),
                _msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_ON_GROUND),
                _msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=mission_mode, system_status=3),
            ])

    conn.on_command_long = _on_cmd
    meta_out = tmp_path / "slow_confirm.meta.json"
    res = mr.run_mission_workflow(
        run_id="slow_confirm_run",
        mode="execute",
        meta_output_path=str(meta_out),
        profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0, post_disarm_ground_settle_s=0.0),
        safety=mr.SafetyConfig(heartbeat_interval_s=0.1, telemetry_stale_warn_s=1.0, telemetry_stale_abort_s=2.0),
        connection_factory=lambda _: conn,
        confirm_callback=_slow_confirm,
        clock=time.monotonic,
        sleeper=time.sleep,
    )
    assert res["status"] == "COMPLETED_NOMINAL"
    assert res["recovery_verified"] is True
    # Multiple GCS heartbeats fired specifically while confirmation slept 0.35 s!
    assert len(conn.sent_gcs_heartbeats) >= 4
    # All 400 queued GLOBAL_POSITION_INT packets drained cleanly (rel_alt_m ~ 0.399 m).
    assert conn.inbox == []


def test_post_confirmation_revalidation_blocks_degraded_gps_before_arm(tmp_path: Path):
    conn = FakeMavlinkConnection(time.monotonic, _preflight_messages())
    _wire_valid_upload(conn, expected_items=8)

    def _confirm_while_gps_drops(_prompt: str) -> bool:
        conn.inbox.append(_msg("GPS_RAW_INT", fix_type=1, satellites_visible=3, eph=9999, h_acc=50000))
        return True

    meta_out = tmp_path / "degraded_recheck.meta.json"
    with pytest.raises(mr.PreflightCheckError, match="revalidation failed"):
        mr.run_mission_workflow(
            run_id="degraded_recheck",
            mode="execute",
            meta_output_path=str(meta_out),
            profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0, post_disarm_ground_settle_s=0.0),
            connection_factory=lambda _: conn,
            confirm_callback=_confirm_while_gps_drops,
            clock=time.monotonic,
            sleeper=time.sleep,
        )
    assert conn.sent_commands == []
    saved = json.loads(meta_out.read_text(encoding="utf-8"))
    assert saved["status"] == "PREFLIGHT_FAILED"


def test_arm_rejected_reverts_mode_from_auto_mission_to_loiter_and_verifies(tmp_path: Path):
    clock = FakeClock(step_on_call=0.05)
    conn = FakeMavlinkConnection(clock, _preflight_messages())
    _wire_valid_upload(conn, expected_items=8)

    def _on_cmd(c, cmd, params):
        mission_mode = _px4_custom_mode(mr.PX4_CUSTOM_MAIN_MODE_AUTO, mr.PX4_CUSTOM_SUB_MODE_AUTO_MISSION)
        loiter_mode = _px4_custom_mode(mr.PX4_CUSTOM_MAIN_MODE_AUTO, mr.PX4_CUSTOM_SUB_MODE_AUTO_LOITER)
        if cmd == mr.MAV.MAV_CMD_MISSION_START:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=mission_mode, system_status=3))
        elif cmd == mr.MAV.MAV_CMD_COMPONENT_ARM_DISARM:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=2))  # DENIED
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=mission_mode, system_status=3))
            c.inbox.append(_msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_ON_GROUND))
        elif cmd == mr.MAV.MAV_CMD_DO_SET_MODE:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=loiter_mode, system_status=3))

    conn.on_command_long = _on_cmd
    meta_out = tmp_path / "arm_reject_revert.meta.json"
    with pytest.raises(mr.FlightAbortError, match="refusing automatic retry"):
        mr.run_mission_workflow(
            run_id="arm_reject_revert",
            mode="execute",
            meta_output_path=str(meta_out),
            profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0),
            connection_factory=lambda _: conn,
            confirm_callback=lambda _: True,
            clock=clock,
            sleeper=lambda _: None,
        )

    arm_cmds = [c for c in conn.sent_commands if c[0] == mr.MAV.MAV_CMD_COMPONENT_ARM_DISARM]
    mode_reverts = [c for c in conn.sent_commands if c[0] == mr.MAV.MAV_CMD_DO_SET_MODE]
    assert len(arm_cmds) == 1
    assert len(mode_reverts) == 1
    assert mode_reverts[0][1][2] == float(mr.PX4_CUSTOM_SUB_MODE_AUTO_LOITER)
    saved = json.loads(meta_out.read_text(encoding="utf-8"))
    assert saved["status"] == "ABORTED_ARM_FAILED_DISARMED_SAFE"
    assert saved["recovery_verified"] is True


def test_arm_timeout_when_vehicle_actually_armed_monitors_recovery_to_disarm(tmp_path: Path):
    clock = FakeClock(step_on_call=0.1)
    conn = FakeMavlinkConnection(clock, _preflight_messages())
    _wire_valid_upload(conn, expected_items=8)

    mission_mode = _px4_custom_mode(mr.PX4_CUSTOM_MAIN_MODE_AUTO, mr.PX4_CUSTOM_SUB_MODE_AUTO_MISSION)
    rtl_mode = _px4_custom_mode(mr.PX4_CUSTOM_MAIN_MODE_AUTO, mr.PX4_CUSTOM_SUB_MODE_AUTO_RTL)
    armed_flag = 29 | mr.SAFETY_ARMED_FLAG

    def _on_cmd(c, cmd, _params):
        if cmd == mr.MAV.MAV_CMD_MISSION_START:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
        elif cmd == mr.MAV.MAV_CMD_COMPONENT_ARM_DISARM:
            # ACK dropped, but PX4 actually armed and lifted off!
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=mission_mode, system_status=4))
            c.inbox.append(_msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_IN_AIR))
        elif cmd == mr.MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=rtl_mode, system_status=4))
            c.inbox.append(_msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_LANDING))
            c.inbox.append(_msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_ON_GROUND))
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=rtl_mode, system_status=3))

    conn.on_command_long = _on_cmd
    meta_out = tmp_path / "arm_timeout_armed.meta.json"
    with pytest.raises(mr.FlightAbortError, match="armed/airborne"):
        mr.run_mission_workflow(
            run_id="arm_timeout_armed",
            mode="execute",
            meta_output_path=str(meta_out),
            profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0),
            safety=mr.SafetyConfig(command_ack_timeout_s=0.5, state_confirm_wait_s=0.5),
            connection_factory=lambda _: conn,
            confirm_callback=lambda _: True,
            clock=clock,
            sleeper=lambda _: None,
        )

    assert any(c[0] == mr.MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH for c in conn.sent_commands)
    saved = json.loads(meta_out.read_text(encoding="utf-8"))
    assert saved["status"] == "ABORTED_AFTER_ARM_ANOMALY"
    assert saved["recovery_verified"] is True


def test_arm_timeout_uncertain_telemetry_does_not_pretend_verified(tmp_path: Path):
    clock = FakeClock(step_on_call=0.05)
    conn = FakeMavlinkConnection(clock, _preflight_messages())
    _wire_valid_upload(conn, expected_items=8)

    def _on_cmd(c, cmd, _params):
        if cmd == mr.MAV.MAV_CMD_MISSION_START:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            idle_mode = _px4_custom_mode(4, 3)
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=idle_mode, system_status=3))
        # ARM ACK and subsequent heartbeats completely dropped.

    conn.on_command_long = _on_cmd
    meta_out = tmp_path / "arm_timeout_uncertain.meta.json"
    with pytest.raises(mr.FlightAbortError, match="unconfirmed"):
        mr.run_mission_workflow(
            run_id="arm_timeout_uncertain",
            mode="execute",
            meta_output_path=str(meta_out),
            profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0),
            safety=mr.SafetyConfig(
                command_ack_timeout_s=0.5,
                state_confirm_wait_s=0.5,
                comms_loss_recovery_wait_s=0.5,
            ),
            connection_factory=lambda _: conn,
            confirm_callback=lambda _: True,
            clock=clock,
            sleeper=lambda _: None,
        )

    saved = json.loads(meta_out.read_text(encoding="utf-8"))
    assert saved["status"] == "ABORTED_ARM_STATE_UNCERTAIN"
    assert saved["recovery_verified"] is False


def test_inflight_recovery_rtl_fallback_to_land_and_comms_loss_honesty():
    # 1. Unexpected mode -> RTL denied -> falls back to LAND -> keeps pumping heartbeats until disarm!
    clock = FakeClock(initial=20.0, step_on_call=0.05)
    armed_flag = 29 | mr.SAFETY_ARMED_FLAG
    posctl_mode = _px4_custom_mode(3, 0)
    land_mode = _px4_custom_mode(4, 6)
    conn = FakeMavlinkConnection(
        clock,
        [
            _msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_IN_AIR),
            _msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=posctl_mode, system_status=4),
        ],
    )

    def _fallback_handler(c, cmd, _p):
        if cmd == mr.MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=2))  # DENIED
        elif cmd == mr.MAV.MAV_CMD_NAV_LAND:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            c.inbox.extend([
                _msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=land_mode, system_status=4),
                _msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_ON_GROUND),
                _msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=land_mode, system_status=3),
            ])

    conn.on_command_long = _fallback_handler
    state = mr.VehicleStateTracker(target_system=1, target_component=1, last_heartbeat_mono=20.0, armed=True)
    gcs_tx = mr.GcsHeartbeatTransmitter(conn, interval_s=0.2, clock=clock)

    status, _reason, note, verified = mr.monitor_mission_until_disarm(
        conn, state, gcs_tx, mr.MissionProfileConfig(), mr.SafetyConfig(recovery_timeout_s=5.0), total_items=10, clock=clock
    )
    assert status == "ABORTED_UNEXPECTED_MODE"
    assert verified is True
    assert "LAND (ACK=ACCEPTED)" in note
    assert [c[0] for c in conn.sent_commands] == [
        mr.MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH,
        mr.MAV.MAV_CMD_NAV_LAND,
    ]
    assert len(conn.sent_gcs_heartbeats) >= 2

    # 2. Comms loss with dead telemetry -> recovery_verified MUST be False.
    clock2 = FakeClock(initial=10.0)
    conn2 = FakeMavlinkConnection(clock2)
    state2 = mr.VehicleStateTracker(
        target_system=1,
        target_component=1,
        last_heartbeat_mono=10.0,
        armed=True,
        landed_state=mr.MAV.MAV_LANDED_STATE_IN_AIR,
        px4_main_mode=4,
        px4_sub_mode=4,
    )
    clock2.advance(6.0)
    status2, _reason2, note2, verified2 = mr.monitor_mission_until_disarm(
        conn2,
        state2,
        mr.GcsHeartbeatTransmitter(conn2, clock=clock2),
        mr.MissionProfileConfig(),
        mr.SafetyConfig(command_ack_timeout_s=0.4, comms_loss_recovery_wait_s=0.4),
        total_items=10,
        clock=clock2,
    )
    assert status2 == "ABORTED_COMMS_LOSS"
    assert verified2 is False
    assert "not telemetry-verified" in note2.lower()


def test_operator_cancel_and_keyboard_interrupt_in_flight_save_metadata(tmp_path: Path):
    clock = FakeClock(step_on_call=0.05)

    # 1. Operator cancel saves diagnostic metadata cleanly.
    conn_cancel = FakeMavlinkConnection(clock, _preflight_messages())
    _wire_valid_upload(conn_cancel, expected_items=8)
    meta_cancel = tmp_path / "cancel.meta.json"
    res_cancel = mr.run_mission_workflow(
        run_id="cancel_run",
        mode="execute",
        meta_output_path=str(meta_cancel),
        profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0),
        connection_factory=lambda _: conn_cancel,
        confirm_callback=lambda _: False,
        clock=clock,
        sleeper=lambda _: None,
    )
    assert res_cancel["status"] == "ABORTED_BY_OPERATOR_BEFORE_ARM"
    assert json.loads(meta_cancel.read_text(encoding="utf-8"))["status"] == "ABORTED_BY_OPERATOR_BEFORE_ARM"

    # 2. Ctrl+C during flight monitors RTL recovery to disarm and writes metadata.
    conn_kbd = FakeMavlinkConnection(clock, _preflight_messages())
    _wire_valid_upload(conn_kbd, expected_items=8)
    rtl_mode = _px4_custom_mode(4, 5)
    mission_mode = _px4_custom_mode(4, 4)
    armed_flag = 29 | mr.SAFETY_ARMED_FLAG

    def _on_cmd_kbd(c, cmd, _p):
        if cmd == mr.MAV.MAV_CMD_MISSION_START:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
        elif cmd == mr.MAV.MAV_CMD_COMPONENT_ARM_DISARM:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=mission_mode, system_status=4))
            c.inbox.append(_msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_IN_AIR))
            def _raise_kbd(_c):
                raise KeyboardInterrupt()
            c.inbox.append(_raise_kbd)
        elif cmd == mr.MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            c.inbox.extend([
                _msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=rtl_mode, system_status=4),
                _msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_ON_GROUND),
                _msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=rtl_mode, system_status=3),
            ])

    conn_kbd.on_command_long = _on_cmd_kbd
    meta_kbd = tmp_path / "kbd.meta.json"
    res_kbd = mr.run_mission_workflow(
        run_id="kbd_run",
        mode="execute",
        meta_output_path=str(meta_kbd),
        profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0, post_disarm_ground_settle_s=0.0),
        safety=mr.SafetyConfig(recovery_timeout_s=5.0),
        connection_factory=lambda _: conn_kbd,
        confirm_callback=lambda _: True,
        clock=clock,
        sleeper=lambda _: None,
    )
    assert res_kbd["status"] == "ABORTED_KEYBOARD_INTERRUPT"
    assert res_kbd["recovery_verified"] is True
    assert json.loads(meta_kbd.read_text(encoding="utf-8"))["recovery_verified"] is True


def test_mission_start_rejected_never_arms_and_recovery_timeout_honest(tmp_path: Path):
    clock = FakeClock(step_on_call=0.05)
    conn = FakeMavlinkConnection(clock, _preflight_messages())
    _wire_valid_upload(conn, expected_items=8)

    loiter_mode = _px4_custom_mode(4, 3)

    def _on_cmd(c, cmd, _p):
        if cmd == mr.MAV.MAV_CMD_MISSION_START:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=2))  # DENIED
        elif cmd == mr.MAV.MAV_CMD_DO_SET_MODE:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=loiter_mode, system_status=3))

    conn.on_command_long = _on_cmd
    meta_out = tmp_path / "mstart_deny.meta.json"
    with pytest.raises(mr.FlightAbortError, match="MAV_CMD_MISSION_START"):
        mr.run_mission_workflow(
            run_id="mstart_deny",
            mode="execute",
            meta_output_path=str(meta_out),
            profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0),
            connection_factory=lambda _: conn,
            confirm_callback=lambda _: True,
            clock=clock,
            sleeper=lambda _: None,
        )
    assert all(c[0] != mr.MAV.MAV_CMD_COMPONENT_ARM_DISARM for c in conn.sent_commands)
    assert json.loads(meta_out.read_text(encoding="utf-8"))["status"] == "ABORTED_MISSION_START_FAILED"

    # Recovery timeout while remaining airborne must return recovery_verified=False
    clock2 = FakeClock(initial=50.0, step_on_call=0.05)
    armed_flag = 29 | mr.SAFETY_ARMED_FLAG
    conn2 = FakeMavlinkConnection(clock2)
    conn2.on_command_long = lambda c, cmd, _p: c.inbox.extend([
        _msg("COMMAND_ACK", command=cmd, result=0),
        _msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=_px4_custom_mode(4, 5), system_status=4),
        _msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_IN_AIR),
    ])
    state2 = mr.VehicleStateTracker(target_system=1, target_component=1, last_heartbeat_mono=50.0, armed=True)
    verified, note = mr.monitor_recovery_until_disarm(
        conn2,
        state2,
        mr.GcsHeartbeatTransmitter(conn2, clock=clock2),
        mr.SafetyConfig(recovery_timeout_s=0.6),
        clock=clock2,
    )
    assert verified is False
    assert "timed out" in note.lower()


def test_cli_main_exit_codes(capsys):
    rc_ok = mr.main(["--run-id", "cli_dry_test", "--mode", "dry-run"])
    assert rc_ok == 0
    stdout_text = capsys.readouterr().out
    out = json.loads(stdout_text[stdout_text.index("{"):])
    assert out["status"] == "DRY_RUN"

    rc_err = mr.main(["--run-id", "cli_bad_alt", "--mode", "dry-run", "--altitude-agl-m", "999"])
    assert rc_err == 1


def test_late_arm_during_loiter_revert_enters_recovery_not_socket_close(tmp_path: Path):
    clock = FakeClock(step_on_call=0.05)
    conn = FakeMavlinkConnection(clock, _preflight_messages())
    _wire_valid_upload(conn, expected_items=8)

    mission_mode = _px4_custom_mode(4, 4)
    rtl_mode = _px4_custom_mode(4, 5)
    armed_flag = 29 | mr.SAFETY_ARMED_FLAG

    def _on_cmd(c, cmd, _p):
        if cmd == mr.MAV.MAV_CMD_MISSION_START:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
        elif cmd == mr.MAV.MAV_CMD_COMPONENT_ARM_DISARM:
            # Initially reports rejected + still disarmed on first heartbeat
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=2))
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=mission_mode, system_status=3))
            c.inbox.append(_msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_ON_GROUND))
        elif cmd == mr.MAV.MAV_CMD_DO_SET_MODE:
            # Late ARM takes effect right while waiting for AUTO.LOITER revert confirmation!
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=mission_mode, system_status=4))
            c.inbox.append(_msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_TAKEOFF))
        elif cmd == mr.MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            c.inbox.extend([
                _msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=rtl_mode, system_status=4),
                _msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_ON_GROUND),
                _msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=rtl_mode, system_status=3),
            ])

    conn.on_command_long = _on_cmd
    meta_out = tmp_path / "late_arm_loiter.meta.json"
    with pytest.raises(mr.FlightAbortError, match="armed/airborne"):
        mr.run_mission_workflow(
            run_id="late_arm_loiter",
            mode="execute",
            meta_output_path=str(meta_out),
            profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0),
            safety=mr.SafetyConfig(heartbeat_interval_s=0.2),
            connection_factory=lambda _: conn,
            confirm_callback=lambda _: True,
            clock=clock,
            sleeper=lambda _: None,
        )

    assert any(c[0] == mr.MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH for c in conn.sent_commands)
    assert len(conn.sent_gcs_heartbeats) >= 3
    saved = json.loads(meta_out.read_text(encoding="utf-8"))
    assert saved["status"] == "ABORTED_AFTER_ARM_ANOMALY"
    assert saved["recovery_verified"] is True


def test_uncertain_state_after_failed_loiter_revert_enters_recovery(tmp_path: Path):
    clock = FakeClock(step_on_call=0.01)
    conn = FakeMavlinkConnection(clock, _preflight_messages())
    _wire_valid_upload(conn, expected_items=8)
    mission_mode = _px4_custom_mode(4, 4)

    def _on_cmd(c, cmd, _p):
        if cmd == mr.MAV.MAV_CMD_MISSION_START:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
        elif cmd == mr.MAV.MAV_CMD_COMPONENT_ARM_DISARM:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=2))
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=mission_mode, system_status=3))
            c.inbox.append(_msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_ON_GROUND))
        elif cmd == mr.MAV.MAV_CMD_DO_SET_MODE:
            # LOITER revert rejected AND telemetry goes silent/stale afterwards.
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=2))

    conn.on_command_long = _on_cmd
    meta_out = tmp_path / "uncertain_loiter.meta.json"
    with pytest.raises(mr.FlightAbortError, match="unconfirmed"):
        mr.run_mission_workflow(
            run_id="uncertain_loiter",
            mode="execute",
            meta_output_path=str(meta_out),
            profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0),
            safety=mr.SafetyConfig(
                telemetry_stale_warn_s=0.5,
                telemetry_stale_abort_s=1.0,
                command_ack_timeout_s=0.4,
                recovery_timeout_s=0.6,
                comms_loss_recovery_wait_s=0.4,
            ),
            connection_factory=lambda _: conn,
            confirm_callback=lambda _: True,
            clock=clock,
            sleeper=lambda _: None,
        )

    # Entered conservative recovery RTL despite LOITER rejection, never claimed verified disarmed.
    assert any(c[0] == mr.MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH for c in conn.sent_commands)
    saved = json.loads(meta_out.read_text(encoding="utf-8"))
    assert saved["status"] == "ABORTED_ARM_STATE_UNCERTAIN"
    assert saved["recovery_verified"] is False


def test_live_recovery_timeout_requires_intervention_and_continues_heartbeats(tmp_path: Path):
    conn = FakeMavlinkConnection(time.monotonic, _preflight_messages())
    _wire_valid_upload(conn, expected_items=8)
    armed_flag = 29 | mr.SAFETY_ARMED_FLAG
    rtl_mode = _px4_custom_mode(4, 5)
    posctl_mode = _px4_custom_mode(3, 0)
    interventions: list[str] = []

    def _on_cmd(c, cmd, _p):
        if cmd == mr.MAV.MAV_CMD_MISSION_START:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
        elif cmd == mr.MAV.MAV_CMD_COMPONENT_ARM_DISARM:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            c.inbox.extend([
                _msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=posctl_mode, system_status=4),
                _msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_IN_AIR),
            ])
        elif cmd == mr.MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH:
            c.inbox.append(_msg("COMMAND_ACK", command=cmd, result=0))
            c.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=armed_flag, custom_mode=rtl_mode, system_status=4))

    conn.on_command_long = _on_cmd

    # Operator waits briefly keeping link alive, then drone finishes landing & disarming during intervention wait!
    def _intervention(prompt: str) -> bool:
        interventions.append(prompt)
        time.sleep(0.15)
        conn.inbox.extend([
            _msg("EXTENDED_SYS_STATE", landed_state=mr.MAV.MAV_LANDED_STATE_ON_GROUND),
            _msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=rtl_mode, system_status=3),
        ])
        time.sleep(0.25)
        return False

    meta_out = tmp_path / "intervention_disarm.meta.json"
    res = mr.run_mission_workflow(
        run_id="intervention_disarm",
        mode="execute",
        meta_output_path=str(meta_out),
        profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0, post_disarm_ground_settle_s=0.0),
        safety=mr.SafetyConfig(
            heartbeat_interval_s=0.1,
            recovery_timeout_s=0.25,
            telemetry_stale_warn_s=2.0,
            telemetry_stale_abort_s=4.0,
        ),
        connection_factory=lambda _: conn,
        confirm_callback=lambda _: True,
        recovery_intervention_callback=_intervention,
        clock=time.monotonic,
        sleeper=time.sleep,
    )
    assert len(interventions) == 1
    assert res["status"] == "ABORTED_UNEXPECTED_MODE"
    assert res["recovery_verified"] is True
    assert len(conn.sent_gcs_heartbeats) >= 3


def test_drain_and_pump_backlog_handles_1200_packets_and_bounds_sustained_load(tmp_path: Path):
    # 1. 1,200 queued packets drain completely across multiple batches while servicing heartbeats!
    clock = FakeClock(initial=10.0, step_on_call=0.0002)
    idle_mode = _px4_custom_mode(4, 3)
    conn = FakeMavlinkConnection(clock)
    for idx in range(1199):
        conn.inbox.append(_msg("GLOBAL_POSITION_INT", lat=473979711, lon=85461637, relative_alt=idx))
    conn.inbox.append(_msg("HEARTBEAT", autopilot=12, base_mode=29, custom_mode=idle_mode, system_status=3))

    state = mr.VehicleStateTracker(target_system=1, target_component=1)
    gcs_tx = mr.GcsHeartbeatTransmitter(conn, interval_s=0.1, clock=clock)
    drained, emptied = mr.drain_and_pump_backlog(
        conn, state, gcs_tx, clock=clock, batch_size=500, max_duration_s=5.0, max_total_packets=5000
    )
    assert emptied is True
    assert len(drained) == 1200
    assert conn.inbox == []
    assert len(conn.sent_gcs_heartbeats) >= 2  # Serviced heartbeats across multiple 500-packet batches!

    # 2. Sustained overload (> max_total_packets / time cap) stops bounded & refuses arming!
    clock2 = FakeClock(initial=20.0, step_on_call=0.0001)
    conn2 = FakeMavlinkConnection(clock2, _preflight_messages())
    _wire_valid_upload(conn2, expected_items=8)

    # Direct bounded drain test under sustained overload:
    flood_state = mr.VehicleStateTracker(target_system=1, target_component=1)
    flood_conn = FakeMavlinkConnection(clock2, [_msg("GLOBAL_POSITION_INT", lat=1, lon=1, relative_alt=i) for i in range(6000)])
    flood_gcs = mr.GcsHeartbeatTransmitter(flood_conn, interval_s=0.05, clock=clock2)
    flood_drained, flood_emptied = mr.drain_and_pump_backlog(
        flood_conn, flood_state, flood_gcs, clock=clock2, batch_size=500, max_duration_s=5.0, max_total_packets=5000
    )
    assert flood_emptied is False
    assert len(flood_drained) == 5000
    assert len(flood_conn.inbox) == 1000
    assert len(flood_conn.sent_gcs_heartbeats) >= 2

    # End-to-end preflight revalidation refuses arming if backlog stays sustained:
    def _confirm_sustained(_prompt: str) -> bool:
        gpi_msg = _msg("GLOBAL_POSITION_INT", lat=473979711, lon=85461637, relative_alt=100)
        remaining_flood = {"n": 15000}

        def _flood_item(_c):
            if remaining_flood["n"] > 0:
                remaining_flood["n"] -= 1
                conn2.inbox.append(_flood_item)
                return gpi_msg
            return None

        conn2.inbox.append(_flood_item)
        return True

    meta_out = tmp_path / "sustained_overload.meta.json"
    with pytest.raises(mr.PreflightCheckError, match="Sustained telemetry backlog"):
        mr.run_mission_workflow(
            run_id="sustained_overload",
            mode="execute",
            meta_output_path=str(meta_out),
            profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0),
            connection_factory=lambda _: conn2,
            confirm_callback=_confirm_sustained,
            clock=clock2,
            sleeper=lambda _: None,
        )
    assert conn2.sent_commands == []


class PymavlinkTimeoutZeroShortCircuitConn(FakeMavlinkConnection):
    """Simulates real pymavlink mavfile.recv_match() where timeout=0.0 returns None
    before reading a packet due to start_time + 0.0 < time.time()."""

    def __init__(self, clock, incoming_script: list[object] | None = None) -> None:
        super().__init__(clock, incoming_script)
        self.observed_nonblocking_timeouts: list[float | None] = []

    def recv_match(self, type=None, blocking=False, timeout=None):
        if not blocking:
            self.observed_nonblocking_timeouts.append(timeout)
            if timeout is not None and timeout <= 0.0:
                return None
        return super().recv_match(
            type=type,
            blocking=blocking,
            timeout=0.0 if timeout is None else timeout,
        )


def test_drain_nonblocking_omits_timeout_zero_and_drains_multitype_queue():
    clock = FakeClock(initial=50.0, step_on_call=0.0001)
    queued = list(_preflight_messages()) + [
        _msg("HIGHRES_IMU", xacc=0.0, yacc=0.0, zacc=-9.81),
        _msg("ATTITUDE", roll=0.0, pitch=0.0, yaw=0.0),
        _msg("LOCAL_POSITION_NED", x=0.1, y=0.2, z=0.0, vx=0.0, vy=0.0),
    ]
    conn = PymavlinkTimeoutZeroShortCircuitConn(clock, queued)
    state = mr.VehicleStateTracker()
    drained = mr._drain_nonblocking(conn, state, clock=clock, max_batch=500)

    assert len(drained) == len(queued)
    assert conn.inbox == []
    assert all(t is None for t in conn.observed_nonblocking_timeouts)
    assert state.target_system == 1
    assert state.last_heartbeat_mono is not None
    assert state.home is not None
    assert state.gps_fix_type == 3
    assert state.est_vel_ratio == pytest.approx(0.02)
    assert state.prearm_check_ok is True


def test_drain_nonblocking_handles_empty_queue_cleanly():
    clock = FakeClock(initial=60.0)
    conn = PymavlinkTimeoutZeroShortCircuitConn(clock, [])
    state = mr.VehicleStateTracker(target_system=1, target_component=1)
    gcs = mr.GcsHeartbeatTransmitter(conn, interval_s=1.0, clock=clock)

    assert mr._drain_nonblocking(conn, state, clock=clock) == []
    drained, emptied = mr.drain_and_pump_backlog(conn, state, gcs, clock=clock)
    assert drained == []
    assert emptied is True
    msgs, _ = mr._pump_connection(conn, state, gcs, clock=clock, block_timeout_s=0.0)
    assert msgs == []


def test_await_confirmation_keeps_heartbeat_fresh_across_high_rate_burst():
    clock = FakeClock(initial=100.0, step_on_call=0.0005)
    conn = PymavlinkTimeoutZeroShortCircuitConn(clock, _preflight_messages())
    state = mr.VehicleStateTracker()
    gcs = mr.GcsHeartbeatTransmitter(conn, interval_s=1.0, clock=clock)
    safety = mr.SafetyConfig()
    mr.wait_for_preflight_ready(conn, state, gcs, safety, clock=clock, sleeper=lambda _: None)

    def _delayed_confirm(_prompt: str) -> bool:
        # Simulate 300 high-rate ATTITUDE/IMU packets arriving ahead of fresh HEARTBEAT
        for _ in range(150):
            conn.inbox.append(_msg("ATTITUDE", roll=0.0, pitch=0.0, yaw=0.0))
            conn.inbox.append(_msg("HIGHRES_IMU", xacc=0.0, yacc=0.0, zacc=-9.81))
        conn.inbox.extend(_preflight_messages())
        return True

    confirmed = mr.await_operator_confirmation(
        conn, state, gcs, "Confirm?",
        confirm_callback=_delayed_confirm, clock=clock, sleeper=lambda _: None,
    )
    assert confirmed is True
    assert conn.inbox == []
    passed, checks, failures = mr.evaluate_preflight_state(state, safety, clock(), gcs)
    assert passed is True
    assert checks["vehicle_connection_and_heartbeat"] is True
    assert failures == []


def test_preserved_abort_behavior_on_stale_heartbeat_and_decline(tmp_path: Path):
    # 1. Genuine stale heartbeat (> telemetry_stale_warn_s) still aborts post-confirm revalidation safely.
    clock = FakeClock(initial=200.0)
    conn = PymavlinkTimeoutZeroShortCircuitConn(clock, _preflight_messages())
    conn.on_mission_clear = lambda c: c.inbox.append(_msg("MISSION_ACK", type=0, mission_type=0, target_system=255, target_component=190))
    conn.on_mission_count = lambda c, n: c.inbox.extend(
        [_msg("MISSION_REQUEST_INT", seq=i, mission_type=0, target_system=255, target_component=190) for i in range(n)]
        + [_msg("MISSION_ACK", type=0, mission_type=0, target_system=255, target_component=190)]
    )

    def _stale_confirm(_prompt: str) -> bool:
        clock.advance(4.0)  # No HEARTBEAT arrives during 4.0s (> 2.5s warn threshold)
        return True

    with pytest.raises(mr.PreflightCheckError, match="No fresh PX4 autopilot HEARTBEAT received"):
        mr.run_mission_workflow(
            run_id="genuine_stale_hb_abort",
            mode="execute",
            meta_output_path=str(tmp_path / "stale_hb.meta.json"),
            profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0),
            connection_factory=lambda _: conn,
            confirm_callback=_stale_confirm,
            clock=clock,
            sleeper=lambda _: None,
        )
    assert conn.sent_commands == []

    # 2. Operator declining confirmation still aborts safely on ground without arming.
    clock2 = FakeClock(initial=300.0)
    conn2 = PymavlinkTimeoutZeroShortCircuitConn(clock2, _preflight_messages())
    conn2.on_mission_clear = lambda c: c.inbox.append(_msg("MISSION_ACK", type=0, mission_type=0, target_system=255, target_component=190))
    conn2.on_mission_count = lambda c, n: c.inbox.extend(
        [_msg("MISSION_REQUEST_INT", seq=i, mission_type=0, target_system=255, target_component=190) for i in range(n)]
        + [_msg("MISSION_ACK", type=0, mission_type=0, target_system=255, target_component=190)]
    )
    meta = mr.run_mission_workflow(
        run_id="decline_abort",
        mode="execute",
        meta_output_path=str(tmp_path / "decline.meta.json"),
        profile=mr.MissionProfileConfig(laps=1, pre_arm_ground_settle_s=0.0),
        connection_factory=lambda _: conn2,
        confirm_callback=lambda _: False,
        clock=clock2,
        sleeper=lambda _: None,
    )
    assert meta["status"] == "ABORTED_BY_OPERATOR_BEFORE_ARM"
    assert conn2.sent_commands == []



