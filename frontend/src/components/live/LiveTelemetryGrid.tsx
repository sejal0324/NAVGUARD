/** Live normalized telemetry panels preserving null semantics, units, and per-stream freshness. */

import { LiveConnectionState, LiveTelemetrySnapshot } from "../../api/live";
import {
  decodeSysStatusSensors,
  formatAngleDegRad,
  formatGpsFixType,
  formatLiveInteger,
  formatLiveNumber,
  formatUtcShortTime,
  SensorBitHealthRow,
} from "../../utils/liveTelemetry";
import { StatusBadge, StatusTone } from "../StatusBadge";

interface LiveTelemetryGridProps {
  snapshot: LiveTelemetrySnapshot | null;
  connectionState: LiveConnectionState;
}

function StreamFreshnessBadge({
  fresh,
  connectionState,
  available,
}: {
  fresh: boolean;
  connectionState: LiveConnectionState;
  available: boolean;
}) {
  if (connectionState === "DISCONNECTED" || connectionState === "DISABLED") {
    return <StatusBadge tone="neutral">UNAVAILABLE</StatusBadge>;
  }
  if (!available) {
    return <StatusBadge tone="neutral">NO DATA</StatusBadge>;
  }
  if (connectionState === "STALE" || !fresh) {
    return <StatusBadge tone="warning">STALE</StatusBadge>;
  }
  return <StatusBadge tone="healthy">FRESH</StatusBadge>;
}

function TelemetryCard({
  title,
  mavMessage,
  freshnessBadge,
  ageMs,
  children,
}: {
  title: string;
  mavMessage: string;
  freshnessBadge: React.ReactNode;
  ageMs?: number | null;
  children: React.ReactNode;
}) {
  return (
    <article className="flex flex-col rounded border border-[#242d3a] bg-[#0f141b] p-3.5">
      <div className="mb-2 flex items-center justify-between gap-2 border-b border-[#242d3a] pb-2">
        <div className="min-w-0">
          <h3 className="truncate text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
            {title}
          </h3>
          <div className="font-mono text-[10px] text-[#6e7681]">
            {mavMessage}
            {typeof ageMs === "number" && Number.isFinite(ageMs)
              ? ` · age ${ageMs.toFixed(0)} ms`
              : ""}
          </div>
        </div>
        {freshnessBadge}
      </div>
      <div className="flex-1">{children}</div>
    </article>
  );
}

function Row({
  label,
  value,
  tone = "normal",
  testId,
}: {
  label: string;
  value: string;
  tone?: "normal" | "good" | "warn" | "bad" | "muted";
  testId?: string;
}) {
  const cls =
    value === "N/A" || tone === "muted"
      ? "text-[#6e7681]"
      : tone === "good"
        ? "text-[#56d364]"
        : tone === "warn"
          ? "text-[#e3b341]"
          : tone === "bad"
            ? "text-[#ff7b72]"
            : "text-[#e6edf3]";

  return (
    <div className="flex items-center justify-between gap-2 border-b border-[#18202c] py-1 text-xs last:border-b-0">
      <span className="truncate text-[#8b949e]">{label}</span>
      <span data-testid={testId} className={`shrink-0 font-mono tabular-nums ${cls}`}>
        {value}
      </span>
    </div>
  );
}

function sensorTone(status: SensorBitHealthRow["status"]): StatusTone {
  switch (status) {
    case "HEALTHY":
      return "healthy";
    case "UNHEALTHY":
      return "critical";
    case "DISABLED":
      return "warning";
    case "NOT_PRESENT":
    default:
      return "neutral";
  }
}

export function LiveTelemetryGrid({ snapshot, connectionState }: LiveTelemetryGridProps) {
  const active =
    snapshot !== null &&
    snapshot.session_id !== null &&
    connectionState !== "DISCONNECTED" &&
    connectionState !== "DISABLED"
      ? snapshot
      : null;

  const ages = active?.freshness.stream_ages_ms ?? {};
  const gps = active?.gps ?? null;
  const gpos = active?.global_position ?? null;
  const local = active?.local_position ?? null;
  const att = active?.attitude ?? null;
  const imu = active?.imu ?? null;
  const baro = active?.barometer ?? null;
  const est = active?.estimator ?? null;
  const sys = active?.sys_status ?? null;
  const derived = active?.derived ?? null;

  const gpsAvailable = gps !== null && (gps.fix_type !== null || gps.latitude_deg !== null);
  const gposAvailable = gpos !== null && gpos.latitude_deg !== null;
  const localAvailable = local !== null && local.north_m !== null;
  const attAvailable = att !== null && att.roll_rad !== null;
  const imuAvailable = imu !== null && (imu.accel_x_mps2 !== null || imu.gyro_x_rad_s !== null);
  const magAvailable = imu !== null && imu.mag_x_gauss !== null;
  const baroAvailable =
    baro !== null && (baro.abs_pressure_hpa !== null || baro.pressure_alt_m !== null);
  const estAvailable = est !== null && (est.flags !== null || est.vel_ratio !== null);
  const sysAvailable =
    sys !== null && (sys.sensors_present !== null || sys.battery_voltage_v !== null);

  const sensorRows = sys ? decodeSysStatusSensors(sys) : [];
  const presentSensors = sensorRows.filter((r) => r.present);
  const estFlags = est ? Object.entries(est.decoded_flags) : [];

  return (
    <section aria-label="Live sensor telemetry values" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
          Normalized Telemetry Readouts (Zero-Imputation Disabled)
        </h2>
        <span className="font-mono text-[11px] text-[#8b949e]">
          {active
            ? `Published ${formatUtcShortTime(active.published_at_utc)} · Onboard domain: ${active.freshness.onboard_time_usec_domain ?? "N/A"}`
            : "Awaiting active PX4 telemetry session"}
        </span>
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
        {/* 1. Raw GNSS */}
        <TelemetryCard
          title="GNSS Raw Telemetry"
          mavMessage="GPS_RAW_INT"
          ageMs={ages.GPS_RAW_INT}
          freshnessBadge={
            <StreamFreshnessBadge
              fresh={gps?.fresh ?? false}
              connectionState={connectionState}
              available={gpsAvailable}
            />
          }
        >
          <Row
            label="Fix Type"
            value={formatGpsFixType(gps?.fix_type)}
            tone={
              gps?.fix_type === null || gps?.fix_type === undefined
                ? "muted"
                : gps.fix_type >= 3
                  ? "good"
                  : "warn"
            }
            testId="live-gps-fix"
          />
          <Row
            label="Position Valid"
            value={
              gps?.position_valid === null || gps?.position_valid === undefined
                ? "N/A"
                : gps.position_valid
                  ? "TRUE"
                  : "FALSE"
            }
            tone={
              gps?.position_valid === null || gps?.position_valid === undefined
                ? "muted"
                : gps.position_valid
                  ? "good"
                  : "bad"
            }
          />
          <Row
            label="Satellites Visible"
            value={formatLiveInteger(gps?.satellites_visible)}
            testId="live-gps-sats"
          />
          <Row label="Latitude" value={formatLiveNumber(gps?.latitude_deg, 7, "°")} testId="live-gps-lat" />
          <Row label="Longitude" value={formatLiveNumber(gps?.longitude_deg, 7, "°")} testId="live-gps-lon" />
          <Row label="Altitude MSL" value={formatLiveNumber(gps?.altitude_msl_m, 2, "m")} />
          <Row
            label="HDOP / VDOP"
            value={
              gps?.hdop === null && gps?.vdop === null
                ? "N/A"
                : `${formatLiveNumber(gps?.hdop, 2)} / ${formatLiveNumber(gps?.vdop, 2)}`
            }
          />
          <Row
            label="H-Acc / V-Acc"
            value={
              gps?.h_acc_m === null && gps?.v_acc_m === null
                ? "N/A"
                : `${formatLiveNumber(gps?.h_acc_m, 2, "m")} / ${formatLiveNumber(gps?.v_acc_m, 2, "m")}`
            }
          />
          <Row
            label="Ground Speed / Course"
            value={
              gps?.velocity_mps === null && gps?.course_deg === null
                ? "N/A"
                : `${formatLiveNumber(gps?.velocity_mps, 2, "m/s")} · ${formatLiveNumber(gps?.course_deg, 1, "°")}`
            }
          />
        </TelemetryCard>

        {/* 2. Fused Global & Local Position */}
        <TelemetryCard
          title="Fused Global & Local Position"
          mavMessage="GLOBAL_POSITION_INT + LOCAL_POSITION_NED"
          ageMs={ages.GLOBAL_POSITION_INT ?? ages.LOCAL_POSITION_NED}
          freshnessBadge={
            <StreamFreshnessBadge
              fresh={(gpos?.fresh ?? false) || (local?.fresh ?? false)}
              connectionState={connectionState}
              available={gposAvailable || localAvailable}
            />
          }
        >
          <Row label="Fused Latitude" value={formatLiveNumber(gpos?.latitude_deg, 7, "°")} />
          <Row label="Fused Longitude" value={formatLiveNumber(gpos?.longitude_deg, 7, "°")} />
          <Row
            label="Alt MSL / Relative Alt"
            value={
              gpos?.altitude_msl_m === null && gpos?.relative_alt_m === null
                ? "N/A"
                : `${formatLiveNumber(gpos?.altitude_msl_m, 2, "m")} / ${formatLiveNumber(gpos?.relative_alt_m, 2, "m")}`
            }
            testId="live-gpos-rel-alt"
          />
          <Row label="Heading" value={formatLiveNumber(gpos?.heading_deg, 1, "°")} />
          <Row label="Local North (X)" value={formatLiveNumber(local?.north_m, 3, "m")} />
          <Row label="Local East (Y)" value={formatLiveNumber(local?.east_m, 3, "m")} />
          <Row label="Local Down (Z)" value={formatLiveNumber(local?.down_m, 3, "m")} />
          <Row
            label="GPS vs Fused Residual"
            value={formatLiveNumber(derived?.horizontal_residual_m, 2, "m")}
            tone={
              derived?.horizontal_residual_m === null ||
              derived?.horizontal_residual_m === undefined
                ? "muted"
                : derived.horizontal_residual_m >= 15.0
                  ? "warn"
                  : "normal"
            }
          />
          <Row
            label="Speeds (GPS / GPOS / NED)"
            value={
              derived?.gps_ground_speed_mps === null &&
              derived?.gpos_ground_speed_mps === null &&
              derived?.local_ground_speed_mps === null
                ? "N/A"
                : `${formatLiveNumber(derived?.gps_ground_speed_mps, 2)} / ${formatLiveNumber(derived?.gpos_ground_speed_mps, 2)} / ${formatLiveNumber(derived?.local_ground_speed_mps, 2)} m/s`
            }
          />
        </TelemetryCard>

        {/* 3. Attitude */}
        <TelemetryCard
          title="Vehicle Attitude & Rates"
          mavMessage="ATTITUDE"
          ageMs={ages.ATTITUDE}
          freshnessBadge={
            <StreamFreshnessBadge
              fresh={att?.fresh ?? false}
              connectionState={connectionState}
              available={attAvailable}
            />
          }
        >
          <Row label="Roll" value={formatAngleDegRad(att?.roll_rad)} testId="live-att-roll" />
          <Row label="Pitch" value={formatAngleDegRad(att?.pitch_rad)} />
          <Row label="Yaw" value={formatAngleDegRad(att?.yaw_rad)} />
          <Row
            label="Roll Rate"
            value={formatLiveNumber(att?.roll_speed_rad_s, 4, "rad/s")}
          />
          <Row
            label="Pitch Rate"
            value={formatLiveNumber(att?.pitch_speed_rad_s, 4, "rad/s")}
          />
          <Row
            label="Yaw Rate"
            value={formatLiveNumber(att?.yaw_speed_rad_s, 4, "rad/s")}
          />
        </TelemetryCard>

        {/* 4. IMU Accel & Gyro */}
        <TelemetryCard
          title="IMU Accelerometer & Gyroscope"
          mavMessage="HIGHRES_IMU (accel + gyro)"
          ageMs={ages.HIGHRES_IMU}
          freshnessBadge={
            <StreamFreshnessBadge
              fresh={imu?.accel_gyro_fresh ?? false}
              connectionState={connectionState}
              available={imuAvailable}
            />
          }
        >
          <Row label="Accel X" value={formatLiveNumber(imu?.accel_x_mps2, 3, "m/s²")} />
          <Row label="Accel Y" value={formatLiveNumber(imu?.accel_y_mps2, 3, "m/s²")} />
          <Row label="Accel Z" value={formatLiveNumber(imu?.accel_z_mps2, 3, "m/s²")} testId="live-imu-az" />
          <Row label="Gyro X" value={formatLiveNumber(imu?.gyro_x_rad_s, 4, "rad/s")} />
          <Row label="Gyro Y" value={formatLiveNumber(imu?.gyro_y_rad_s, 4, "rad/s")} />
          <Row label="Gyro Z" value={formatLiveNumber(imu?.gyro_z_rad_s, 4, "rad/s")} />
          <Row
            label="fields_updated Mask"
            value={
              imu?.fields_updated !== null && imu?.fields_updated !== undefined
                ? `0x${imu.fields_updated.toString(16)}`
                : "N/A"
            }
          />
        </TelemetryCard>

        {/* 5. Magnetometer & Barometer */}
        <TelemetryCard
          title="Magnetometer & Barometer"
          mavMessage="HIGHRES_IMU (mag + pressure)"
          ageMs={ages.HIGHRES_IMU_MAG ?? ages.HIGHRES_IMU_BARO ?? ages.HIGHRES_IMU}
          freshnessBadge={
            <StreamFreshnessBadge
              fresh={(imu?.mag_fresh ?? false) || (baro?.baro_fresh ?? false)}
              connectionState={connectionState}
              available={magAvailable || baroAvailable}
            />
          }
        >
          <Row label="Mag X" value={formatLiveNumber(imu?.mag_x_gauss, 4, "G")} />
          <Row label="Mag Y" value={formatLiveNumber(imu?.mag_y_gauss, 4, "G")} />
          <Row label="Mag Z" value={formatLiveNumber(imu?.mag_z_gauss, 4, "G")} />
          <Row label="Abs Pressure" value={formatLiveNumber(baro?.abs_pressure_hpa, 2, "hPa")} />
          <Row label="Diff Pressure" value={formatLiveNumber(baro?.diff_pressure_hpa, 2, "hPa")} />
          <Row label="Pressure Alt" value={formatLiveNumber(baro?.pressure_alt_m, 2, "m")} />
          <Row label="Temperature" value={formatLiveNumber(baro?.temperature_c, 1, "°C")} />
        </TelemetryCard>

        {/* 6. Estimator Status & SYS_STATUS */}
        <TelemetryCard
          title="EKF2 Estimator & System Health"
          mavMessage="ESTIMATOR_STATUS + SYS_STATUS"
          ageMs={ages.ESTIMATOR_STATUS ?? ages.SYS_STATUS}
          freshnessBadge={
            <StreamFreshnessBadge
              fresh={(est?.fresh ?? false) || (sys?.fresh ?? false)}
              connectionState={connectionState}
              available={estAvailable || sysAvailable}
            />
          }
        >
          <Row
            label="Innovation Vel / Horiz / Vert"
            value={
              est?.vel_ratio === null &&
              est?.pos_horiz_ratio === null &&
              est?.pos_vert_ratio === null
                ? "N/A"
                : `${formatLiveNumber(est?.vel_ratio, 3)} / ${formatLiveNumber(est?.pos_horiz_ratio, 3)} / ${formatLiveNumber(est?.pos_vert_ratio, 3)}`
            }
          />
          <Row
            label="Innovation Mag / HAGL / TAS"
            value={
              est?.mag_ratio === null && est?.hagl_ratio === null && est?.tas_ratio === null
                ? "N/A"
                : `${formatLiveNumber(est?.mag_ratio, 3)} / ${formatLiveNumber(est?.hagl_ratio, 3)} / ${formatLiveNumber(est?.tas_ratio, 3)}`
            }
          />
          <Row
            label="EKF Pos Accuracy (H / V)"
            value={
              est?.pos_horiz_accuracy_m === null && est?.pos_vert_accuracy_m === null
                ? "N/A"
                : `${formatLiveNumber(est?.pos_horiz_accuracy_m, 2, "m")} / ${formatLiveNumber(est?.pos_vert_accuracy_m, 2, "m")}`
            }
          />
          <Row
            label="CPU Load / Battery"
            value={
              sys?.cpu_load_pct === null && sys?.battery_voltage_v === null
                ? "N/A"
                : `${formatLiveNumber(sys?.cpu_load_pct, 1, "%")} · ${formatLiveNumber(sys?.battery_voltage_v, 2, "V")} (${formatLiveInteger(sys?.battery_remaining_pct, "%")})`
            }
          />
          <Row
            label="Comm Drop / Errors"
            value={
              sys?.drop_rate_comm_pct === null && sys?.errors_comm === null
                ? "N/A"
                : `${formatLiveNumber(sys?.drop_rate_comm_pct, 2, "%")} · err ${formatLiveInteger(sys?.errors_comm)}`
            }
          />

          {estFlags.length > 0 && (
            <div className="mt-2 border-t border-[#18202c] pt-2">
              <div className="mb-1 font-mono text-[10px] uppercase text-[#8b949e]">
                EKF2 Flags
              </div>
              <div className="flex flex-wrap gap-1">
                {estFlags.map(([name, val]) => (
                  <StatusBadge key={name} tone={val ? "healthy" : "neutral"}>
                    {name}:{val ? "1" : "0"}
                  </StatusBadge>
                ))}
              </div>
            </div>
          )}

          {presentSensors.length > 0 && (
            <div className="mt-2 border-t border-[#18202c] pt-2">
              <div className="mb-1 font-mono text-[10px] uppercase text-[#8b949e]">
                SYS_STATUS Present Sensors
              </div>
              <div className="flex flex-wrap gap-1">
                {presentSensors.map((row) => (
                  <StatusBadge key={row.bit} tone={sensorTone(row.status)}>
                    {row.label}: {row.status}
                  </StatusBadge>
                ))}
              </div>
            </div>
          )}
        </TelemetryCard>
      </div>
    </section>
  );
}
