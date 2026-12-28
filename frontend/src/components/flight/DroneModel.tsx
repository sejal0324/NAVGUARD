import { forwardRef, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";

interface DroneModelProps {
  /** Animate rotor spin visually while replay is actively playing. */
  spinning?: boolean;
  /** Highlight frame accent color (e.g. warning when orientation missing). */
  orientationAvailable?: boolean;
}

const ARM_OFFSET = 0.42;

const MOTOR_POSITIONS: ReadonlyArray<{
  x: number;
  z: number;
  isFront: boolean;
  isRight: boolean;
  spinDir: 1 | -1;
}> = [
  // Forward is -Z, Right is +X
  { x: ARM_OFFSET, z: -ARM_OFFSET, isFront: true, isRight: true, spinDir: 1 },
  { x: -ARM_OFFSET, z: -ARM_OFFSET, isFront: true, isRight: false, spinDir: -1 },
  { x: ARM_OFFSET, z: ARM_OFFSET, isFront: false, isRight: true, spinDir: -1 },
  { x: -ARM_OFFSET, z: ARM_OFFSET, isFront: false, isRight: false, spinDir: 1 },
];

/**
 * Procedural X-frame quadcopter model built from Three.js primitives.
 * Body local convention:
 * - Forward nose points along -Z_local (matches North at yaw=0)
 * - Right side points along +X_local (matches East at yaw=0)
 * - Up points along +Y_local (matches -Down)
 */
export const DroneModel = forwardRef<THREE.Group, DroneModelProps>(function DroneModel(
  { spinning = false, orientationAvailable = true },
  ref,
) {
  const rotorRefs = useRef<Array<THREE.Group | null>>([null, null, null, null]);

  useFrame((_, delta) => {
    const rate = spinning ? 26 : 0;
    if (rate === 0) return;
    for (let i = 0; i < rotorRefs.current.length; i += 1) {
      const rotor = rotorRefs.current[i];
      if (rotor) {
        rotor.rotation.y += delta * rate * MOTOR_POSITIONS[i].spinDir;
      }
    }
  });

  const chassisColor = orientationAvailable ? "#25303d" : "#3a3526";
  const canopyAccent = orientationAvailable ? "#5b9bd5" : "#d29922";

  return (
    <group ref={ref} name="navguard-quadcopter">
      {/* Main central avionics fuselage */}
      <mesh position={[0, 0.02, 0]} castShadow>
        <boxGeometry args={[0.28, 0.09, 0.44]} />
        <meshStandardMaterial color={chassisColor} metalness={0.55} roughness={0.35} />
      </mesh>

      {/* Top avionics canopy / GPS mast deck */}
      <mesh position={[0, 0.08, 0.02]}>
        <boxGeometry args={[0.2, 0.05, 0.28]} />
        <meshStandardMaterial color="#18202a" metalness={0.4} roughness={0.45} />
      </mesh>

      {/* GPS antenna puck */}
      <mesh position={[0, 0.135, 0.06]}>
        <cylinderGeometry args={[0.045, 0.045, 0.024, 16]} />
        <meshStandardMaterial color="#1f2732" metalness={0.3} roughness={0.5} />
      </mesh>

      {/* Underside battery pack */}
      <mesh position={[0, -0.045, 0.02]}>
        <boxGeometry args={[0.16, 0.055, 0.28]} />
        <meshStandardMaterial color="#141920" metalness={0.2} roughness={0.6} />
      </mesh>

      {/* Front direction indicator: bright heading nose cone & chevron bar pointing toward -Z */}
      <mesh position={[0, 0.03, -0.27]}>
        <boxGeometry args={[0.14, 0.05, 0.1]} />
        <meshStandardMaterial color="#d29922" emissive="#d29922" emissiveIntensity={0.45} />
      </mesh>
      <mesh position={[0, 0.03, -0.36]} rotation={[-Math.PI / 2, 0, 0]}>
        <coneGeometry args={[0.06, 0.12, 4]} />
        <meshStandardMaterial color={canopyAccent} emissive={canopyAccent} emissiveIntensity={0.55} />
      </mesh>

      {/* Landing skids */}
      {([-0.14, 0.14] as const).map((skidX) => (
        <group key={`skid-${skidX}`}>
          <mesh position={[skidX, -0.14, 0]} rotation={[Math.PI / 2, 0, 0]}>
            <cylinderGeometry args={[0.012, 0.012, 0.48, 8]} />
            <meshStandardMaterial color="#445160" metalness={0.6} roughness={0.4} />
          </mesh>
          <mesh position={[skidX, -0.08, -0.14]}>
            <cylinderGeometry args={[0.01, 0.01, 0.12, 8]} />
            <meshStandardMaterial color="#445160" metalness={0.6} roughness={0.4} />
          </mesh>
          <mesh position={[skidX, -0.08, 0.14]}>
            <cylinderGeometry args={[0.01, 0.01, 0.12, 8]} />
            <meshStandardMaterial color="#445160" metalness={0.6} roughness={0.4} />
          </mesh>
        </group>
      ))}

      {/* Four diagonal arms rotated 45 degrees in XZ */}
      <mesh position={[0, 0.015, 0]} rotation={[0, Math.PI / 4, 0]}>
        <boxGeometry args={[1.22, 0.035, 0.055]} />
        <meshStandardMaterial color="#2f3b4a" metalness={0.6} roughness={0.35} />
      </mesh>
      <mesh position={[0, 0.015, 0]} rotation={[0, -Math.PI / 4, 0]}>
        <boxGeometry args={[1.22, 0.035, 0.055]} />
        <meshStandardMaterial color="#2f3b4a" metalness={0.6} roughness={0.35} />
      </mesh>

      {/* Motors, navigation tip LEDs, and propellers */}
      {MOTOR_POSITIONS.map((m, idx) => {
        const navLedColor = m.isRight ? "#3fb950" : "#f85149";
        return (
          <group key={`motor-${idx}`} position={[m.x, 0.04, m.z]}>
            {/* Brushless motor bell */}
            <mesh>
              <cylinderGeometry args={[0.055, 0.055, 0.06, 16]} />
              <meshStandardMaterial color="#4a5869" metalness={0.75} roughness={0.25} />
            </mesh>
            {/* Motor shaft */}
            <mesh position={[0, 0.045, 0]}>
              <cylinderGeometry args={[0.014, 0.014, 0.035, 10]} />
              <meshStandardMaterial color="#b0bac5" metalness={0.85} roughness={0.2} />
            </mesh>
            {/* Navigation tip beacon (port red / starboard green, brighter forward) */}
            <mesh position={[0, -0.035, 0]}>
              <sphereGeometry args={[0.022, 10, 10]} />
              <meshStandardMaterial
                color={navLedColor}
                emissive={navLedColor}
                emissiveIntensity={m.isFront ? 0.9 : 0.35}
              />
            </mesh>
            {/* Rotating two-blade propeller + subtle rotor disc */}
            <group
              ref={(el) => {
                rotorRefs.current[idx] = el;
              }}
              position={[0, 0.06, 0]}
            >
              <mesh>
                <boxGeometry args={[0.42, 0.008, 0.036]} />
                <meshStandardMaterial
                  color={m.isFront ? "#93c5fd" : "#9ca3af"}
                  metalness={0.35}
                  roughness={0.4}
                />
              </mesh>
              <mesh rotation={[Math.PI / 2, 0, 0]}>
                <ringGeometry args={[0.195, 0.215, 24]} />
                <meshBasicMaterial
                  color={m.isFront ? "#5b9bd5" : "#64748b"}
                  transparent
                  opacity={0.35}
                  side={THREE.DoubleSide}
                />
              </mesh>
            </group>
          </group>
        );
      })}
    </group>
  );
});
