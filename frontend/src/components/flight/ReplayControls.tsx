import {
  ChevronLeft,
  ChevronRight,
  Pause,
  Play,
  Square,
} from "lucide-react";

import { FlightTelemetrySample } from "../../api/flight";
import { PLAYBACK_SPEEDS, PlaybackSpeed } from "../../utils/flightReplay";

export interface ReplayControlsProps {
  samples: readonly FlightTelemetrySample[];
  currentIndex: number;
  isPlaying: boolean;
  speed: PlaybackSpeed;
  reachedBoundary: boolean;
  inGapRegion: boolean;
  onTogglePlay: () => void;
  onStopReset: () => void;
  onStepBack: () => void;
  onStepForward: () => void;
  onSpeedChange: (speed: PlaybackSpeed) => void;
  onSeekRelativeTime: (relativeTimeS: number) => void;
}

export function formatDurationSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) {
    return "00:00.00";
  }
  const safe = Math.max(0, seconds);
  const mins = Math.floor(safe / 60);
  const secs = safe - mins * 60;
  return `${String(mins).padStart(2, "0")}:${secs.toFixed(2).padStart(5, "0")}`;
}

export function ReplayControls({
  samples,
  currentIndex,
  isPlaying,
  speed,
  reachedBoundary,
  inGapRegion,
  onTogglePlay,
  onStopReset,
  onStepBack,
  onStepForward,
  onSpeedChange,
  onSeekRelativeTime,
}: ReplayControlsProps) {
  const hasSamples = samples.length > 0;
  const currentSample =
    hasSamples && currentIndex >= 0 && currentIndex < samples.length
      ? samples[currentIndex]
      : null;
  const lastSample = hasSamples ? samples[samples.length - 1] : null;

  const totalDurationS = lastSample ? Math.max(0, lastSample.relative_time_s) : 0;
  const currentTimeS = currentSample ? currentSample.relative_time_s : 0;

  return (
    <section
      aria-label="Flight replay controls"
      className="rounded border border-[#242d3a] bg-[#0f141b] p-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={!hasSamples}
            onClick={onTogglePlay}
            aria-label={isPlaying ? "Pause replay" : "Play replay"}
            className="inline-flex items-center gap-1.5 rounded border border-[#2f5b88] bg-[#162b40] px-3 py-1.5 font-mono text-xs font-medium text-[#e6edf3] hover:bg-[#1c3854] disabled:cursor-not-allowed disabled:opacity-45"
          >
            {isPlaying ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
            {isPlaying ? "Pause" : "Play"}
          </button>

          <button
            type="button"
            disabled={!hasSamples}
            onClick={onStopReset}
            aria-label="Stop and reset replay"
            className="inline-flex items-center gap-1.5 rounded border border-[#242d3a] bg-[#0d1117] px-2.5 py-1.5 font-mono text-xs text-[#c9d1d9] hover:border-[#344154] hover:bg-[#161c25] disabled:cursor-not-allowed disabled:opacity-45"
          >
            <Square className="h-3.5 w-3.5" />
            Stop
          </button>

          <div className="ml-1 flex items-center gap-1">
            <button
              type="button"
              disabled={!hasSamples || currentIndex <= 0}
              onClick={onStepBack}
              aria-label="Step backward one frame"
              title="Previous frame"
              className="rounded border border-[#242d3a] bg-[#0d1117] p-1.5 text-[#c9d1d9] hover:border-[#344154] hover:bg-[#161c25] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              disabled={!hasSamples || currentIndex >= samples.length - 1}
              onClick={onStepForward}
              aria-label="Step forward one frame"
              title="Next frame"
              className="rounded border border-[#242d3a] bg-[#0d1117] p-1.5 text-[#c9d1d9] hover:border-[#344154] hover:bg-[#161c25] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        {/* Timestamp & Frame Readout */}
        <div className="flex flex-wrap items-center gap-3 font-mono text-xs">
          <div className="tabular-nums text-[#e6edf3]">
            <span>{formatDurationSeconds(currentTimeS)}</span>
            <span className="mx-1 text-[#8b949e]">/</span>
            <span className="text-[#8b949e]">{formatDurationSeconds(totalDurationS)}</span>
          </div>
          <div className="rounded border border-[#242d3a] bg-[#0d1117] px-2 py-0.5 text-[11px] tabular-nums text-[#8b949e]">
            {hasSamples ? `Frame ${currentIndex + 1} / ${samples.length}` : "No Frames"}
          </div>
          {currentSample?.received_at_utc && (
            <div className="hidden text-[11px] text-[#8b949e] xl:block">
              UTC: {currentSample.received_at_utc}
            </div>
          )}
        </div>

        {/* Speed Selector */}
        <div className="flex items-center gap-1">
          <span className="mr-1 font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
            Speed
          </span>
          {PLAYBACK_SPEEDS.map((spd) => (
            <button
              key={spd}
              type="button"
              onClick={() => onSpeedChange(spd)}
              className={`rounded border px-2 py-1 font-mono text-[11px] tabular-nums transition-colors ${
                speed === spd
                  ? "border-[#5b9bd5] bg-[#16283d] text-[#e6edf3]"
                  : "border-[#242d3a] bg-[#0d1117] text-[#8b949e] hover:border-[#344154] hover:text-[#e6edf3]"
              }`}
            >
              {spd}x
            </button>
          ))}
        </div>
      </div>

      {/* Deterministic Timeline Scrubber */}
      <div className="mt-3 flex items-center gap-3">
        <input
          type="range"
          aria-label="Flight replay timeline"
          min={0}
          max={totalDurationS > 0 ? totalDurationS : 1}
          step={totalDurationS > 0 ? Math.min(0.05, totalDurationS / Math.max(samples.length, 1)) : 0.05}
          value={totalDurationS > 0 ? currentTimeS : 0}
          disabled={!hasSamples || totalDurationS <= 0}
          onChange={(e) => onSeekRelativeTime(Number(e.target.value))}
          className="h-1.5 w-full cursor-pointer accent-[#5b9bd5] disabled:cursor-not-allowed disabled:opacity-40"
        />
      </div>

      {/* Boundary / Gap Status */}
      {(reachedBoundary || inGapRegion) && (
        <div className="mt-2 flex flex-wrap items-center gap-2 font-mono text-[11px]">
          {reachedBoundary && (
            <span className="rounded border border-[#2d4a34] bg-[#122618] px-2 py-0.5 text-[#56d364]">
              PLAYBACK STOPPED AT SESSION END BOUNDARY
            </span>
          )}
          {inGapRegion && (
            <span className="rounded border border-[#5a4218] bg-[#2a2110] px-2 py-0.5 text-[#e3b341]">
              TELEMETRY GAP (&gt;2s): INTERPOLATION DISABLED
            </span>
          )}
        </div>
      )}
    </section>
  );
}
