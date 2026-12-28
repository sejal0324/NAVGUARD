import { Component, ErrorInfo, ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { Grid, Html, OrbitControls } from "@react-three/drei";
import type { OrbitControls as OrbitControlsImpl } from "three-stdlib";
import * as THREE from "three";
import { Camera, Compass, LocateFixed, RotateCcw } from "lucide-react";

import { FlightTelemetrySample } from "../../api/flight";
import { NormalizedDiagnosticEvent } from "../../utils/anomalyLinks";
import {
  computeSceneBounds,
  nedToScenePosition,
  radToDeg,
  Vec3Tuple,
} from "../../utils/flightCoordinates";
import {
  buildContiguousTrajectorySegments,
  resolveReplayPoseAtTimestampNs,
} from "../../utils/flightReplay";
import { DroneModel } from "./DroneModel";

export type CameraMode = "free" | "follow" | "top" | "side";

export interface AnomalySceneMarker {
  event: NormalizedDiagnosticEvent;
  scenePosition: Vec3Tuple;
  color: string;
}

interface WebGlErrorBoundaryProps {
  children: ReactNode;
}

interface WebGlErrorBoundaryState {
  hasError: boolean;
  message: string;
}

class WebGlErrorBoundary extends Component<WebGlErrorBoundaryProps, WebGlErrorBoundaryState> {
  constructor(props: WebGlErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, message: "" };
  }

  static getDerivedStateFromError(error: Error): WebGlErrorBoundaryState {
    return { hasError: true, message: error.message || "WebGL initialization failed." };
  }

  componentDidCatch(_error: Error, _info: ErrorInfo): void {
    // Error handled in UI state without uncaught crash
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="flex h-full min-h-[360px] flex-col items-center justify-center rounded border border-[#242d3a] bg-[#0b0f14] p-6 text-center">
          <div className="font-mono text-xs font-semibold uppercase tracking-wider text-[#d29922]">
            3D WebGL Renderer Unavailable
          </div>
          <p className="mt-2 max-w-md text-xs text-[#8b949e]">
            {this.state.message} Telemetry tables and synchronized time-series charts remain
            operational below.
          </p>
        </div>
      );
    }
    return this.props.children;
  }
}

interface SegmentBufferData {
  futureLine: THREE.Line;
  pastLine: THREE.Line;
  pastGeometry: THREE.BufferGeometry;
  pointEndSampleIndices: number[];
}

function buildSampleIndexBySegment(
  samples: readonly FlightTelemetrySample[],
): Array<{ points: Vec3Tuple[]; sampleIndices: number[] }> {
  const result: Array<{ points: Vec3Tuple[]; sampleIndices: number[] }> = [];
  let points: Vec3Tuple[] = [];
  let sampleIndices: number[] = [];
  let prevSample: FlightTelemetrySample | null = null;

  for (let i = 0; i < samples.length; i += 1) {
    const s = samples[i];
    const pt = nedToScenePosition(s.north_m, s.east_m, s.down_m);
    const gapBreak =
      prevSample !== null &&
      (s.session_id !== prevSample.session_id ||
        s.timestamp_ns < prevSample.timestamp_ns ||
        s.timestamp_ns - prevSample.timestamp_ns > 2_000_000_000);

    if (pt === null || gapBreak) {
      if (points.length > 0) {
        result.push({ points, sampleIndices });
        points = [];
        sampleIndices = [];
      }
    }

    if (pt !== null) {
      points.push(pt);
      sampleIndices.push(i);
    }
    prevSample = s;
  }
  if (points.length > 0) {
    result.push({ points, sampleIndices });
  }
  return result;
}

interface FlightSceneContentProps {
  samples: readonly FlightTelemetrySample[];
  playheadNsRef: React.MutableRefObject<number>;
  isPlaying: boolean;
  positionAvailable: boolean;
  orientationAvailable: boolean;
  cameraMode: CameraMode;
  resetCounter: number;
  anomalyMarkers: readonly AnomalySceneMarker[];
  selectedAnomalyId: string | null;
  onSelectAnomaly?: (event: NormalizedDiagnosticEvent) => void;
}

function FlightSceneContent({
  samples,
  playheadNsRef,
  isPlaying,
  positionAvailable,
  orientationAvailable,
  cameraMode,
  resetCounter,
  anomalyMarkers,
  selectedAnomalyId,
  onSelectAnomaly,
}: FlightSceneContentProps) {
  const droneRef = useRef<THREE.Group | null>(null);
  const beaconRef = useRef<THREE.Mesh | null>(null);
  const dropLineRef = useRef<THREE.Line | null>(null);
  const controlsRef = useRef<OrbitControlsImpl | null>(null);
  const prevFollowPosRef = useRef<THREE.Vector3 | null>(null);
  const lastModeAppliedRef = useRef<string>("");

  const { camera } = useThree();

  const segmentsWithIdx = useMemo(() => buildSampleIndexBySegment(samples), [samples]);
  const allPoints = useMemo(() => buildContiguousTrajectorySegments(samples).flat(), [samples]);
  const bounds = useMemo(() => computeSceneBounds(allPoints), [allPoints]);

  const segmentObjects = useMemo<SegmentBufferData[]>(() => {
    const futureMat = new THREE.LineBasicMaterial({
      color: "#2b4560",
      transparent: true,
      opacity: 0.65,
    });
    const pastMat = new THREE.LineBasicMaterial({
      color: "#63b3ed",
      transparent: true,
      opacity: 0.98,
    });

    return segmentsWithIdx.map(({ points, sampleIndices }) => {
      const vecs = points.map((p) => new THREE.Vector3(p[0], p[1], p[2]));
      const futureGeo = new THREE.BufferGeometry().setFromPoints(vecs);
      const pastGeo = new THREE.BufferGeometry().setFromPoints(vecs);
      pastGeo.setDrawRange(0, 0);
      return {
        futureLine: new THREE.Line(futureGeo, futureMat),
        pastLine: new THREE.Line(pastGeo, pastMat),
        pastGeometry: pastGeo,
        pointEndSampleIndices: sampleIndices,
      };
    });
  }, [segmentsWithIdx]);

  const dropLineObj = useMemo(() => {
    const geo = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(0, 0, 0),
      new THREE.Vector3(0, 0, 0),
    ]);
    const mat = new THREE.LineBasicMaterial({
      color: "#4a6380",
      transparent: true,
      opacity: 0.55,
    });
    return new THREE.Line(geo, mat);
  }, []);

  useEffect(() => {
    return () => {
      for (const seg of segmentObjects) {
        seg.futureLine.geometry.dispose();
        seg.pastGeometry.dispose();
      }
    };
  }, [segmentObjects]);

  useEffect(() => {
    return () => {
      dropLineObj.geometry.dispose();
    };
  }, [dropLineObj]);

  // Apply explicit camera view presets or camera resets cleanly without fighting free orbit
  useEffect(() => {
    const controls = controlsRef.current;
    if (!controls) return;
    const modeSignature = `${cameraMode}:${resetCounter}:${bounds.center.join(",")}`;
    if (lastModeAppliedRef.current === modeSignature && cameraMode === "free") {
      return;
    }
    lastModeAppliedRef.current = modeSignature;

    const pose = resolveReplayPoseAtTimestampNs(samples, playheadNsRef.current);
    const dronePos = pose?.scenePosition ?? bounds.center;
    const dist = Math.max(14, bounds.radius * 1.9);

    if (cameraMode === "top") {
      camera.position.set(bounds.center[0], bounds.center[1] + dist * 1.35, bounds.center[2] + 0.01);
      controls.target.set(bounds.center[0], bounds.center[1], bounds.center[2]);
      controls.update();
    } else if (cameraMode === "side") {
      camera.position.set(bounds.center[0] + dist * 1.25, bounds.center[1] + dist * 0.15, bounds.center[2]);
      controls.target.set(bounds.center[0], bounds.center[1], bounds.center[2]);
      controls.update();
    } else if (cameraMode === "follow") {
      const targetVec = new THREE.Vector3(dronePos[0], dronePos[1], dronePos[2]);
      camera.position.set(targetVec.x + 8, targetVec.y + 5.5, targetVec.z + 10);
      controls.target.copy(targetVec);
      prevFollowPosRef.current = targetVec.clone();
      controls.update();
    } else {
      // free preset / reset
      camera.position.set(
        bounds.center[0] + dist * 0.85,
        Math.max(8, bounds.center[1] + dist * 0.65),
        bounds.center[2] + dist * 0.95,
      );
      controls.target.set(bounds.center[0], bounds.center[1], bounds.center[2]);
      controls.update();
    }
  }, [bounds, camera, cameraMode, playheadNsRef, resetCounter, samples]);

  useFrame(() => {
    const pose = resolveReplayPoseAtTimestampNs(samples, playheadNsRef.current);
    const scenePos = pose?.scenePosition ?? [0, 0, 0];

    if (droneRef.current) {
      if (positionAvailable && pose?.scenePosition) {
        droneRef.current.position.set(scenePos[0], scenePos[1], scenePos[2]);
      } else {
        droneRef.current.position.set(0, 1.5, 0);
      }

      if (orientationAvailable && pose?.sceneEulerYxz) {
        droneRef.current.rotation.order = "YXZ";
        droneRef.current.rotation.set(
          pose.sceneEulerYxz[0],
          pose.sceneEulerYxz[1],
          pose.sceneEulerYxz[2],
        );
      } else {
        droneRef.current.rotation.order = "YXZ";
        droneRef.current.rotation.set(0, 0, 0);
      }
    }

    if (beaconRef.current) {
      if (positionAvailable && pose?.scenePosition) {
        beaconRef.current.visible = true;
        beaconRef.current.position.set(scenePos[0], scenePos[1], scenePos[2]);
      } else {
        beaconRef.current.visible = false;
      }
    }

    if (dropLineRef.current) {
      if (positionAvailable && pose?.scenePosition) {
        dropLineRef.current.visible = true;
        const posAttr = dropLineRef.current.geometry.getAttribute(
          "position",
        ) as THREE.BufferAttribute;
        posAttr.setXYZ(0, scenePos[0], scenePos[1], scenePos[2]);
        posAttr.setXYZ(1, scenePos[0], 0, scenePos[2]);
        posAttr.needsUpdate = true;
      } else {
        dropLineRef.current.visible = false;
      }
    }

    // Update past vs future trajectory draw ranges deterministically from sampleIndex
    const currentSampleIdx = pose?.sampleIndex ?? -1;
    for (const seg of segmentObjects) {
      const idxArr = seg.pointEndSampleIndices;
      if (currentSampleIdx < 0 || idxArr.length === 0 || currentSampleIdx < idxArr[0]) {
        seg.pastGeometry.setDrawRange(0, 0);
        continue;
      }
      if (currentSampleIdx >= idxArr[idxArr.length - 1]) {
        seg.pastGeometry.setDrawRange(0, idxArr.length);
        continue;
      }
      let lo = 0;
      let hi = idxArr.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (idxArr[mid] <= currentSampleIdx) {
          lo = mid;
        } else {
          hi = mid - 1;
        }
      }
      seg.pastGeometry.setDrawRange(0, lo + 1);
    }

    // Follow camera smoothly preserves user's orbit offset around the moving drone
    if (cameraMode === "follow" && controlsRef.current && positionAvailable && pose?.scenePosition) {
      const currTarget = new THREE.Vector3(scenePos[0], scenePos[1], scenePos[2]);
      if (prevFollowPosRef.current) {
        const delta = currTarget.clone().sub(prevFollowPosRef.current);
        camera.position.add(delta);
        controlsRef.current.target.add(delta);
      } else {
        controlsRef.current.target.copy(currTarget);
      }
      prevFollowPosRef.current = currTarget;
      controlsRef.current.update();
    } else if (cameraMode !== "follow") {
      prevFollowPosRef.current = null;
    }
  });

  const gridExtent = Math.max(80, Math.ceil(bounds.radius * 3.5));

  return (
    <>
      <color attach="background" args={["#090d13"]} />
      <ambientLight intensity={0.75} />
      <directionalLight position={[25, 45, 20]} intensity={1.35} color="#f0f6fc" />
      <directionalLight position={[-20, 15, -25]} intensity={0.45} color="#74a9d8" />

      <Grid
        position={[0, 0, 0]}
        args={[gridExtent, gridExtent]}
        cellSize={2}
        cellThickness={0.5}
        cellColor="#1b232e"
        sectionSize={10}
        sectionThickness={1}
        sectionColor="#2a3647"
        fadeDistance={gridExtent * 1.4}
        fadeStrength={1.2}
      />

      {/* Explicit XYZ Axis Reference at local NED origin (0,0,0): +X=East, +Y=Up(-D), +Z=South(-N) */}
      <axesHelper args={[5]} />
      <Html position={[0, 0.2, -6.2]} center distanceFactor={28}>
        <span className="pointer-events-none select-none rounded border border-[#242d3a] bg-[#0f141b]/90 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[#5b9bd5]">
          N (-Z)
        </span>
      </Html>
      <Html position={[6.2, 0.2, 0]} center distanceFactor={28}>
        <span className="pointer-events-none select-none rounded border border-[#242d3a] bg-[#0f141b]/90 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[#f85149]">
          E (+X)
        </span>
      </Html>
      <Html position={[0, 5.8, 0]} center distanceFactor={28}>
        <span className="pointer-events-none select-none rounded border border-[#242d3a] bg-[#0f141b]/90 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[#56d364]">
          +ALT (-D / +Y)
        </span>
      </Html>

      {/* Past and Future trajectory lines */}
      {segmentObjects.map((seg, i) => (
        <group key={`traj-seg-${i}`}>
          <primitive object={seg.futureLine} />
          <primitive object={seg.pastLine} />
        </group>
      ))}

      {/* Vertical altitude drop-line to ground plane */}
      <primitive ref={dropLineRef} object={dropLineObj} />

      {/* Current position marker sphere */}
      <mesh ref={beaconRef} visible={false}>
        <sphereGeometry args={[0.18, 12, 12]} />
        <meshBasicMaterial color="#63b3ed" transparent opacity={0.45} />
      </mesh>

      {/* Severity-colored clickable trajectory anomaly markers */}
      {anomalyMarkers.map((marker) => {
        const isSelected = selectedAnomalyId === marker.event.id;
        return (
          <group key={`anom-marker-${marker.event.id}`} position={marker.scenePosition}>
            <mesh
              onClick={(e) => {
                e.stopPropagation();
                onSelectAnomaly?.(marker.event);
              }}
            >
              <sphereGeometry args={[isSelected ? 0.42 : 0.28, 14, 14]} />
              <meshStandardMaterial
                color={marker.color}
                emissive={marker.color}
                emissiveIntensity={isSelected ? 0.95 : 0.45}
              />
            </mesh>
            {isSelected && (
              <mesh rotation={[Math.PI / 2, 0, 0]}>
                <ringGeometry args={[0.55, 0.72, 24]} />
                <meshBasicMaterial
                  color={marker.color}
                  side={THREE.DoubleSide}
                  transparent
                  opacity={0.9}
                />
              </mesh>
            )}
          </group>
        );
      })}

      {/* Quadcopter model */}
      <DroneModel
        ref={droneRef}
        spinning={isPlaying}
        orientationAvailable={orientationAvailable}
      />

      <OrbitControls
        ref={controlsRef}
        makeDefault
        enableDamping
        dampingFactor={0.08}
        minDistance={2}
        maxDistance={Math.max(120, bounds.radius * 6)}
      />
    </>
  );
}

export interface FlightSceneCanvasProps {
  samples: readonly FlightTelemetrySample[];
  playheadNsRef: React.MutableRefObject<number>;
  currentSample: FlightTelemetrySample | null;
  isPlaying: boolean;
  positionAvailable: boolean;
  orientationAvailable: boolean;
  replayAvailable: boolean;
  anomalyMarkers?: readonly AnomalySceneMarker[];
  selectedAnomalyId?: string | null;
  onSelectAnomaly?: (event: NormalizedDiagnosticEvent) => void;
}

export function FlightSceneCanvas({
  samples,
  playheadNsRef,
  currentSample,
  isPlaying,
  positionAvailable,
  orientationAvailable,
  replayAvailable,
  anomalyMarkers = [],
  selectedAnomalyId = null,
  onSelectAnomaly,
}: FlightSceneCanvasProps) {
  const [cameraMode, setCameraMode] = useState<CameraMode>("free");
  const [resetCounter, setResetCounter] = useState(0);

  const rollDeg = radToDeg(currentSample?.roll_rad);
  const pitchDeg = radToDeg(currentSample?.pitch_rad);
  const yawDeg = radToDeg(currentSample?.yaw_rad);

  const fmt = (v: number | null | undefined, digits = 2, suffix = "") =>
    v !== null && v !== undefined && Number.isFinite(v) ? `${v.toFixed(digits)}${suffix}` : "N/A";

  return (
    <div className="relative flex h-[470px] w-full flex-col overflow-hidden rounded border border-[#242d3a] bg-[#090d13]">
      {/* Top overlay toolbar */}
      <div className="z-10 flex flex-wrap items-center justify-between gap-2 border-b border-[#1c2430] bg-[#0f141b]/95 px-3 py-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 rounded border border-[#29435f] bg-[#132234] px-2 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-[#74a9d8]">
            <Compass className="h-3 w-3" />
            HISTORICAL TELEMETRY REPLAY
          </span>
          {!positionAvailable && replayAvailable && (
            <span className="rounded border border-[#5a4218] bg-[#2a2110] px-2 py-0.5 font-mono text-[10px] uppercase text-[#e3b341]">
              POSITION N/A — ATTITUDE ONLY
            </span>
          )}
          {!orientationAvailable && replayAvailable && (
            <span className="rounded border border-[#5a4218] bg-[#2a2110] px-2 py-0.5 font-mono text-[10px] uppercase text-[#e3b341]">
              ATTITUDE UNAVAILABLE — NEUTRAL RENDER
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1">
          <span className="mr-1 inline-flex items-center gap-1 font-mono text-[10px] uppercase text-[#8b949e]">
            <Camera className="h-3 w-3" /> View:
          </span>
          {(
            [
              { id: "free", label: "Free" },
              { id: "follow", label: "Follow" },
              { id: "top", label: "Top" },
              { id: "side", label: "Side" },
            ] as const
          ).map((mode) => (
            <button
              key={mode.id}
              type="button"
              onClick={() => setCameraMode(mode.id)}
              className={`rounded border px-2 py-0.5 font-mono text-[11px] transition-colors ${
                cameraMode === mode.id
                  ? "border-[#5b9bd5] bg-[#16283d] text-[#e6edf3]"
                  : "border-[#242d3a] bg-[#0d1117] text-[#8b949e] hover:border-[#344154] hover:text-[#e6edf3]"
              }`}
            >
              {mode.label}
            </button>
          ))}
          <button
            type="button"
            onClick={() => {
              setCameraMode("free");
              setResetCounter((c) => c + 1);
            }}
            className="ml-1 inline-flex items-center gap-1 rounded border border-[#242d3a] bg-[#0d1117] px-2 py-0.5 font-mono text-[11px] text-[#c9d1d9] hover:border-[#344154] hover:bg-[#161c25]"
          >
            <RotateCcw className="h-3 w-3" />
            Reset Camera
          </button>
        </div>
      </div>

      {/* Main 3D viewport */}
      <div className="relative flex-1">
        {!replayAvailable || samples.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center p-6 text-center">
            <LocateFixed className="h-7 w-7 text-[#8b949e]" />
            <div className="mt-2 font-mono text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
              3D Flight Replay Unavailable
            </div>
            <p className="mt-1 max-w-md text-xs text-[#8b949e]">
              The selected dataset or session does not contain usable LOCAL_POSITION_NED or
              ATTITUDE telemetry streams with valid alignment timestamps.
            </p>
          </div>
        ) : (
          <WebGlErrorBoundary>
            <Canvas
              camera={{ fov: 48, near: 0.1, far: 2500, position: [14, 12, 16] }}
              dpr={[1, 2]}
              gl={{ antialias: true, powerPreference: "default" }}
            >
              <FlightSceneContent
                samples={samples}
                playheadNsRef={playheadNsRef}
                isPlaying={isPlaying}
                positionAvailable={positionAvailable}
                orientationAvailable={orientationAvailable}
                cameraMode={cameraMode}
                resetCounter={resetCounter}
                anomalyMarkers={anomalyMarkers}
                selectedAnomalyId={selectedAnomalyId}
                onSelectAnomaly={onSelectAnomaly}
              />
            </Canvas>
          </WebGlErrorBoundary>
        )}

        {/* HUD overlay: Coordinates & Orientation */}
        <div className="pointer-events-none absolute bottom-2.5 left-2.5 rounded border border-[#242d3a] bg-[#0b0f14]/88 px-2.5 py-1.5 font-mono text-[11px] text-[#c9d1d9]">
          <div className="text-[10px] uppercase tracking-wider text-[#8b949e]">
            NED Position &amp; Attitude
          </div>
          <div className="mt-0.5 grid grid-cols-3 gap-x-3 gap-y-0.5 tabular-nums">
            <span>N: {fmt(currentSample?.north_m, 2, "m")}</span>
            <span>E: {fmt(currentSample?.east_m, 2, "m")}</span>
            <span>D: {fmt(currentSample?.down_m, 2, "m")}</span>
            <span>R: {fmt(rollDeg, 1, "°")}</span>
            <span>P: {fmt(pitchDeg, 1, "°")}</span>
            <span>Y: {fmt(yawDeg, 1, "°")}</span>
          </div>
        </div>

        {/* Trajectory legend */}
        <div className="pointer-events-none absolute bottom-2.5 right-2.5 rounded border border-[#242d3a] bg-[#0b0f14]/88 px-2.5 py-1.5 font-mono text-[10px] text-[#8b949e]">
          <div className="flex items-center gap-2">
            <span className="inline-block h-0.5 w-3 bg-[#63b3ed]" />
            <span>Past Path</span>
            <span className="ml-2 inline-block h-0.5 w-3 bg-[#2b4560]" />
            <span>Future Path</span>
          </div>
          <div className="mt-0.5 text-[9px] text-[#6e7681]">
            Scene Frame: +X East · +Y Up (-D) · -Z North
          </div>
        </div>
      </div>
    </div>
  );
}

export default FlightSceneCanvas;
