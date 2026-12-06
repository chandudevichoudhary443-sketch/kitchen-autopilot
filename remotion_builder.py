import json
from pathlib import Path

PACKAGE_JSON = {
    "name": "kitchen-remotion-studio",
    "version": "3.0.0",
    "private": True,
    "dependencies": {
        "@remotion/cli": "^4.0.0",
        "react": "18.3.1",
        "react-dom": "18.3.1",
        "remotion": "^4.0.0",
    },
    "devDependencies": {
        "@types/react": "18.3.1",
        "typescript": "5.6.3",
    },
}

TSCONFIG_JSON = {
    "compilerOptions": {
        "target": "ES2020",
        "module": "ESNext",
        "moduleResolution": "Bundler",
        "jsx": "react-jsx",
        "strict": False,
        "esModuleInterop": True,
        "skipLibCheck": True,
    },
    "include": ["src"],
}

REMOTION_CONFIG_TS = """import { Config } from "@remotion/cli/config";

Config.setVideoImageFormat("jpeg");
Config.setOverwriteOutput(true);
"""

INDEX_TS = """import { registerRoot } from "remotion";
import { RemotionRoot } from "./Root";

registerRoot(RemotionRoot);
"""

ROOT_TSX = """import React from "react";
import { Composition } from "remotion";
import { KitchenVideo, KitchenVideoProps } from "./KitchenVideo";

const defaultTheme = {
  activeWordColor: "#00E5FF",
  numberHighlightColor: "#4ADE80",
  spotlightWordColor: "#FFD600",
  spotlightBgPrimary: "#0A3D91",
  spotlightBgSecondary: "#051B42",
  lightLeakColor: "#00E5FF",
  hookAccentColor: "#4ADE80",
  baseZoomEnd: 1.05,
  microPunchZoomMax: 1.09,
  captionFontSize: 62,
  captionBottomPx: 390,
  calloutScale: 1.0,
  captionScale: 1.0,
};

const defaultShortProps: KitchenVideoProps = {
  videoFile: "short_bg.mp4",
  audioFile: "short_audio.mp3",
  durationInFrames: 450,
  isShort: true,
  sourceIsVertical: true,
  channelName: "SMART KITCHEN FINDS",
  productName: "SMART KITCHEN FIND",
  hookAccent: "SMART FIND",
  hasRealPrice: false,
  spotlightBeats: [],
  flashTimes: [],
  punchTimes: [],
  chunks: [],
  theme: defaultTheme,
};

const defaultLongProps: KitchenVideoProps = {
  ...defaultShortProps,
  videoFile: "long_bg.mp4",
  audioFile: "long_audio.mp3",
  durationInFrames: 900,
  isShort: false,
  theme: {
    ...defaultTheme,
    captionFontSize: 36,
    captionBottomPx: 38,
  },
};

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <Composition
        id="ShortVideo"
        component={KitchenVideo}
        durationInFrames={450}
        fps={30}
        width={1080}
        height={1920}
        defaultProps={defaultShortProps}
        calculateMetadata={({ props }) => ({
          durationInFrames: Math.max(90, Math.round(props.durationInFrames || 450)),
        })}
      />
      <Composition
        id="LongVideo"
        component={KitchenVideo}
        durationInFrames={900}
        fps={30}
        width={1280}
        height={720}
        defaultProps={defaultLongProps}
        calculateMetadata={({ props }) => ({
          durationInFrames: Math.max(120, Math.round(props.durationInFrames || 900)),
        })}
      />
    </>
  );
};
"""

KITCHEN_VIDEO_TSX = """import React from "react";
import {
  AbsoluteFill,
  Audio,
  OffthreadVideo,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

export interface WordItem {
  text: string;
  start: number;
  end: number;
}

export interface CaptionChunk {
  start: number;
  end: number;
  words: WordItem[];
}

export interface SpotlightBeat {
  label: string;
  start: number;
  end: number;
}

export interface VideoTheme {
  activeWordColor: string;
  numberHighlightColor: string;
  spotlightWordColor: string;
  spotlightBgPrimary: string;
  spotlightBgSecondary: string;
  lightLeakColor: string;
  hookAccentColor: string;
  baseZoomEnd: number;
  microPunchZoomMax: number;
  captionFontSize: number;
  captionBottomPx: number;
  calloutScale: number;
  captionScale: number;
}

export interface KitchenVideoProps {
  videoFile: string;
  audioFile: string;
  durationInFrames: number;
  isShort: boolean;
  sourceIsVertical: boolean;
  channelName: string;
  productName: string;
  hookAccent: string;
  hasRealPrice: boolean;
  spotlightBeats: SpotlightBeat[];
  flashTimes: number[];
  punchTimes: number[];
  chunks: CaptionChunk[];
  theme: VideoTheme;
}

const FONT_STACK =
  "'Montserrat', 'DejaVu Sans', 'Liberation Sans', 'Arial Black', sans-serif";

const STROKE_SHADOW_HEAVY = [
  "-4px -4px 0 #000",
  "4px -4px 0 #000",
  "-4px 4px 0 #000",
  "4px 4px 0 #000",
  "0px -4px 0 #000",
  "0px 4px 0 #000",
  "-4px 0px 0 #000",
  "4px 0px 0 #000",
  "0px 8px 18px rgba(0,0,0,0.85)",
].join(", ");

const STROKE_SHADOW_MEDIUM = [
  "-2.5px -2.5px 0 #000",
  "2.5px -2.5px 0 #000",
  "-2.5px 2.5px 0 #000",
  "2.5px 2.5px 0 #000",
  "0px 5px 14px rgba(0,0,0,0.88)",
].join(", ");

export const KitchenVideo: React.FC<KitchenVideoProps> = ({
  videoFile,
  audioFile,
  isShort,
  sourceIsVertical,
  channelName,
  productName,
  hookAccent,
  hasRealPrice,
  spotlightBeats,
  flashTimes,
  punchTimes,
  chunks,
  theme,
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const currentTime = frame / fps;
  const totalSec = durationInFrames / fps;

  const t: VideoTheme = {
    activeWordColor: theme?.activeWordColor || "#00E5FF",
    numberHighlightColor: theme?.numberHighlightColor || "#4ADE80",
    spotlightWordColor: theme?.spotlightWordColor || "#FFD600",
    spotlightBgPrimary: theme?.spotlightBgPrimary || "#0A3D91",
    spotlightBgSecondary: theme?.spotlightBgSecondary || "#051B42",
    lightLeakColor: theme?.lightLeakColor || "#00E5FF",
    hookAccentColor: theme?.hookAccentColor || "#4ADE80",
    baseZoomEnd: theme?.baseZoomEnd ?? 1.05,
    microPunchZoomMax: theme?.microPunchZoomMax ?? 1.09,
    captionFontSize: theme?.captionFontSize || (isShort ? 62 : 36),
    captionBottomPx: theme?.captionBottomPx ?? (isShort ? 390 : 38),
    calloutScale: theme?.calloutScale ?? 1.0,
    captionScale: theme?.captionScale ?? 1.0,
  };

  // 1) Smooth base Ken Burns + Beat-Synced Micro-Punch Zooms (never jerky)
  const baseZoom = interpolate(
    frame,
    [0, durationInFrames],
    [1.0, t.baseZoomEnd],
    { extrapolateRight: "clamp" }
  );

  let punchBoost = 0;
  for (const pt of punchTimes || []) {
    const dt = currentTime - pt;
    if (dt >= 0 && dt <= 0.65) {
      const up = interpolate(dt, [0, 0.14], [0, 1], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      });
      const settle = interpolate(dt, [0.14, 0.65], [1, 0], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      });
      punchBoost = Math.max(punchBoost, Math.min(up, settle) * (t.microPunchZoomMax - 1.0));
    }
  }
  const activeZoom = baseZoom + punchBoost;

  // 2) Beat-Synced Cyan Light-Leak Flash Overlay (matches reference transition feel)
  let flashOpacity = 0;
  for (const ft of flashTimes || []) {
    const dt = currentTime - ft;
    if (dt >= -0.05 && dt <= 0.34) {
      const val = interpolate(dt, [-0.05, 0.06, 0.34], [0, 0.62, 0], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      });
      flashOpacity = Math.max(flashOpacity, val);
    }
  }

  // 3) Opening Hook Impact Accent (0.3s -> 2.4s, clean bold stroke pop, no fake rain)
  const hookStart = Math.round(0.3 * fps);
  const hookEnd = Math.round(2.4 * fps);
  const showHook = Boolean(hookAccent) && frame >= hookStart && frame <= hookEnd;
  const hookSpring = spring({
    frame: frame - hookStart,
    fps,
    config: { damping: 12, stiffness: 210 },
  });
  const hookFadeOut = interpolate(frame, [hookEnd - 8, hookEnd], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  // 4) Dynamic Studio Spotlight Beat (like the reference's bold Blue + Yellow feature beat)
  const beats = (spotlightBeats || []).filter((b) => b && b.label);
  const activeBeat = beats.find(
    (b) => currentTime >= b.start && currentTime <= b.end
  );
  const beatLocalFrame = activeBeat
    ? Math.max(0, Math.round((currentTime - activeBeat.start) * fps))
    : 0;
  const beatTotalFrames = activeBeat
    ? Math.max(12, Math.round((activeBeat.end - activeBeat.start) * fps))
    : 30;
  const beatSpring = activeBeat
    ? spring({
        frame: beatLocalFrame,
        fps,
        config: { damping: 13, stiffness: 220 },
      })
    : 0;
  const beatOpacity = activeBeat
    ? interpolate(
        beatLocalFrame,
        [0, 4, Math.max(5, beatTotalFrames - 5), beatTotalFrames],
        [0, 1, 1, 0],
        { extrapolateLeft: "clamp", extrapolateRight: "clamp" }
      )
    : 0;

  // 5) End CTA Banner (last 3.4s, strictly separated from captions)
  const ctaStartSec = Math.max(totalSec - 3.4, 1.5);
  const showCta = currentTime >= ctaStartSec;
  const ctaSpring = spring({
    frame: frame - Math.round(ctaStartSec * fps),
    fps,
    config: { damping: 14, stiffness: 170 },
  });

  // 6) Active Borderless ALL-CAPS Caption Chunk
  const safeChunks = chunks || [];
  const activeChunk = safeChunks.find(
    (ch) => currentTime >= ch.start && currentTime <= ch.end
  );
  const chunkPop = activeChunk
    ? spring({
        frame: Math.max(0, Math.round((currentTime - activeChunk.start) * fps)),
        fps,
        config: { damping: 15, stiffness: 260 },
      })
    : 1;

  // Retention Progress Bar
  const progressPct = interpolate(frame, [0, durationInFrames], [0, 100], {
    extrapolateRight: "clamp",
  });

  const videoSrc = staticFile(videoFile);
  const audioSrc = staticFile(audioFile);

  const computedCapFont = Math.round(t.captionFontSize * t.captionScale);
  const computedSpotlightFont = Math.round((isShort ? 104 : 62) * t.calloutScale);
  const computedHookFont = Math.round((isShort ? 88 : 50) * t.calloutScale);

  // During a Short spotlight beat, frame the product inside a crisp floating card over bold blue studio backdrop
  const inShortSpotlight = Boolean(isShort && activeBeat);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#070B14",
        fontFamily: FONT_STACK,
        overflow: "hidden",
      }}
    >
      <style>{`@import url('https://fonts.googleapis.com/css2?family=Montserrat:wght@800;900&display=swap');`}</style>
      <Audio src={audioSrc} />

      {/* =======================================================
          1. MAIN VIDEO LAYER (With Dynamic Spotlight Studio Mode)
         ======================================================= */}
      {isShort || !sourceIsVertical ? (
        <AbsoluteFill
          style={{
            background: inShortSpotlight
              ? `radial-gradient(circle at 50% 45%, ${t.spotlightBgPrimary} 0%, ${t.spotlightBgSecondary} 100%)`
              : "#070B14",
            overflow: "hidden",
          }}
        >
          <div
            style={{
              position: "absolute",
              inset: 0,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              paddingTop: inShortSpotlight ? 180 : 0,
              paddingBottom: inShortSpotlight ? 240 : 0,
            }}
          >
            <div
              style={{
                width: inShortSpotlight ? "84%" : "100%",
                height: inShortSpotlight ? "66%" : "100%",
                borderRadius: inShortSpotlight ? 34 : 0,
                overflow: "hidden",
                border: inShortSpotlight
                  ? "4px solid rgba(255,255,255,0.28)"
                  : "none",
                boxShadow: inShortSpotlight
                  ? "0 28px 70px rgba(0,0,0,0.65)"
                  : "none",
                transform: inShortSpotlight
                  ? `scale(${interpolate(beatSpring, [0, 1], [0.92, 1.0])})`
                  : "none",
              }}
            >
              <OffthreadVideo
                src={videoSrc}
                muted
                style={{
                  width: "100%",
                  height: "100%",
                  objectFit: "cover",
                  transform: `scale(${activeZoom})`,
                  filter: "contrast(1.06) saturate(1.14)",
                }}
              />
            </div>
          </div>

          {/* Clean edge readability scrim (subtle, never blocks product) */}
          {!inShortSpotlight && (
            <div
              style={{
                position: "absolute",
                inset: 0,
                background: isShort
                  ? "linear-gradient(180deg, rgba(0,0,0,0.34) 0%, rgba(0,0,0,0) 20%, rgba(0,0,0,0) 64%, rgba(0,0,0,0.62) 100%)"
                  : "linear-gradient(180deg, rgba(0,0,0,0.24) 0%, rgba(0,0,0,0) 22%, rgba(0,0,0,0) 70%, rgba(0,0,0,0.68) 100%)",
              }}
            />
          )}
        </AbsoluteFill>
      ) : (
        /* 16:9 LONG VIDEO WITH VERTICAL SOURCE: Creator Studio Split Frame */
        <AbsoluteFill style={{ overflow: "hidden" }}>
          <OffthreadVideo
            src={videoSrc}
            muted
            style={{
              width: "100%",
              height: "100%",
              objectFit: "cover",
              transform: "scale(1.18)",
              filter: activeBeat
                ? "blur(32px) brightness(0.32) saturate(1.4)"
                : "blur(28px) brightness(0.42) saturate(1.25)",
            }}
          />
          {activeBeat && (
            <div
              style={{
                position: "absolute",
                inset: 0,
                background: `radial-gradient(circle at 50% 45%, ${t.spotlightBgPrimary}CC 0%, ${t.spotlightBgSecondary}EE 100%)`,
                opacity: beatOpacity * 0.85,
              }}
            />
          )}

          {/* Centered vertical product window */}
          <div
            style={{
              position: "absolute",
              inset: 0,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              paddingBottom: 62,
            }}
          >
            <div
              style={{
                height: 560,
                width: 328,
                borderRadius: 26,
                overflow: "hidden",
                border: activeBeat
                  ? `3px solid ${t.spotlightWordColor}`
                  : "2px solid rgba(255,255,255,0.24)",
                boxShadow: "0 24px 60px rgba(0,0,0,0.68)",
                backgroundColor: "#000",
              }}
            >
              <OffthreadVideo
                src={videoSrc}
                muted
                style={{
                  width: "100%",
                  height: "100%",
                  objectFit: "cover",
                  transform: `scale(${activeZoom})`,
                  filter: "contrast(1.06) saturate(1.14)",
                }}
              />
            </div>
          </div>

          {/* Left side dynamic brand + product + live feature checklist */}
          <div
            style={{
              position: "absolute",
              left: 42,
              top: 64,
              width: 370,
              display: "flex",
              flexDirection: "column",
              gap: 14,
            }}
          >
            <div
              style={{
                display: "inline-flex",
                alignSelf: "flex-start",
                padding: "7px 16px",
                borderRadius: 999,
                backgroundColor: "rgba(0, 229, 255, 0.16)",
                border: `1.5px solid ${t.activeWordColor}`,
                color: t.activeWordColor,
                fontSize: 14,
                fontWeight: 900,
                letterSpacing: 1.5,
                textTransform: "uppercase",
              }}
            >
              {channelName}
            </div>
            <div
              style={{
                color: "#FFFFFF",
                fontSize: 30,
                fontWeight: 900,
                lineHeight: 1.15,
                textTransform: "uppercase",
                textShadow: STROKE_SHADOW_MEDIUM,
              }}
            >
              {productName}
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 6 }}>
              {beats.slice(0, 3).map((b, idx) => {
                const isLit = activeBeat?.label === b.label;
                return (
                  <div
                    key={idx}
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 10,
                      padding: "10px 16px",
                      borderRadius: 14,
                      backgroundColor: isLit
                        ? t.spotlightWordColor
                        : "rgba(10, 16, 30, 0.72)",
                      border: isLit
                        ? `2px solid ${t.spotlightWordColor}`
                        : "1px solid rgba(255,255,255,0.16)",
                      color: isLit ? "#070B14" : "#FFFFFF",
                      fontSize: 18,
                      fontWeight: 900,
                      textTransform: "uppercase",
                      letterSpacing: 0.8,
                      transform: isLit ? "scale(1.05)" : "scale(1)",
                    }}
                  >
                    <span
                      style={{
                        width: 9,
                        height: 9,
                        borderRadius: "50%",
                        backgroundColor: isLit ? "#070B14" : t.activeWordColor,
                        flexShrink: 0,
                      }}
                    />
                    <span>{b.label}</span>
                  </div>
                );
              })}
            </div>
          </div>

          <div
            style={{
              position: "absolute",
              left: 0,
              right: 0,
              bottom: 0,
              height: 140,
              background:
                "linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(0,0,0,0.82) 100%)",
            }}
          />
        </AbsoluteFill>
      )}

      {/* =======================================================
          2. CYAN LIGHT-LEAK FLASH TRANSITION OVERLAY
         ======================================================= */}
      {flashOpacity > 0.01 && (
        <AbsoluteFill
          style={{
            pointerEvents: "none",
            opacity: flashOpacity,
            background: `radial-gradient(circle at 28% 58%, #FFFFFF 0%, ${t.lightLeakColor} 32%, rgba(0,229,255,0) 72%)`,
            mixBlendMode: "screen",
            zIndex: 22,
          }}
        />
      )}

      {/* =======================================================
          3. TOP RETENTION PROGRESS BAR
         ======================================================= */}
      <div
        style={{
          position: "absolute",
          top: 0,
          left: 0,
          right: 0,
          height: isShort ? 9 : 6,
          backgroundColor: "rgba(255,255,255,0.14)",
          zIndex: 45,
        }}
      >
        <div
          style={{
            height: "100%",
            width: `${progressPct}%`,
            background: `linear-gradient(90deg, ${t.activeWordColor} 0%, ${t.spotlightWordColor} 100%)`,
          }}
        />
      </div>

      {/* =======================================================
          4. OPENING HOOK ACCENT (Bold Creator Stroke Pop — No Cheap Rain)
         ======================================================= */}
      {showHook && !activeBeat && (
        <div
          style={{
            position: "absolute",
            top: isShort ? 155 : 32,
            right: isShort ? undefined : 42,
            left: isShort ? 0 : undefined,
            width: isShort ? "100%" : undefined,
            display: "flex",
            justifyContent: "center",
            zIndex: 30,
            opacity: hookFadeOut,
            transform: `scale(${interpolate(hookSpring, [0, 1], [0.55, 1])})`,
          }}
        >
          <div
            style={{
              color: hasRealPrice ? t.hookAccentColor : t.spotlightWordColor,
              fontSize: computedHookFont,
              fontWeight: 900,
              letterSpacing: 2,
              textTransform: "uppercase",
              textAlign: "center",
              maxWidth: isShort ? "86%" : undefined,
              textShadow: isShort ? STROKE_SHADOW_HEAVY : STROKE_SHADOW_MEDIUM,
              WebkitTextStroke: isShort ? "3px #000000" : "2px #000000",
            }}
          >
            {hookAccent}
          </div>
        </div>
      )}

      {/* =======================================================
          5. DYNAMIC SPOTLIGHT KEYWORD BEAT (Bold Yellow Impact Header)
         ======================================================= */}
      {activeBeat && (
        <div
          style={{
            position: "absolute",
            top: isShort ? 130 : 34,
            right: isShort ? 0 : 42,
            left: isShort ? 0 : sourceIsVertical ? undefined : 0,
            display: "flex",
            justifyContent: "center",
            zIndex: 32,
            opacity: beatOpacity,
            transform: `scale(${interpolate(beatSpring, [0, 1], [0.65, 1])})`,
          }}
        >
          <div
            style={{
              color: t.spotlightWordColor,
              fontSize: computedSpotlightFont,
              fontWeight: 900,
              letterSpacing: 3,
              lineHeight: 1.05,
              textTransform: "uppercase",
              textAlign: "center",
              maxWidth: isShort ? "88%" : 420,
              textShadow: isShort ? STROKE_SHADOW_HEAVY : STROKE_SHADOW_MEDIUM,
              WebkitTextStroke: isShort ? "4px #000000" : "2.5px #000000",
            }}
          >
            {activeBeat.label}
          </div>
        </div>
      )}

      {/* =======================================================
          6. BORDERLESS CREATOR ALL-CAPS CAPTIONS (Cyan Active Word)
         ======================================================= */}
      {activeChunk && !inShortSpotlight && (
        <div
          style={{
            position: "absolute",
            left: 0,
            right: 0,
            bottom: t.captionBottomPx,
            display: "flex",
            justifyContent: "center",
            padding: isShort ? "0 68px" : "0 88px",
            zIndex: 36,
          }}
        >
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              justifyContent: "center",
              alignItems: "baseline",
              gap: isShort ? "10px 16px" : "6px 12px",
              maxWidth: "94%",
              transform: `scale(${interpolate(chunkPop, [0, 1], [0.92, 1])})`,
            }}
          >
            {activeChunk.words.map((w, idx) => {
              const isSpoken =
                currentTime >= w.start - 0.025 && currentTime <= w.end + 0.045;
              const isNumber = /[$0-9]/.test(w.text);
              const activeColor = isNumber
                ? t.numberHighlightColor
                : t.activeWordColor;
              return (
                <span
                  key={`${idx}-${w.text}`}
                  style={{
                    fontSize: computedCapFont,
                    fontWeight: 900,
                    lineHeight: 1.12,
                    textTransform: "uppercase",
                    letterSpacing: 0.6,
                    color: isSpoken ? activeColor : "#FFFFFF",
                    transform: isSpoken ? "scale(1.13)" : "scale(1)",
                    display: "inline-block",
                    textShadow: isShort
                      ? STROKE_SHADOW_HEAVY
                      : STROKE_SHADOW_MEDIUM,
                    WebkitTextStroke: isShort ? "2.5px #000000" : "1.5px #000000",
                  }}
                >
                  {w.text}
                </span>
              );
            })}
          </div>
        </div>
      )}

      {/* =======================================================
          7. END CTA BANNER (Dedicated Non-Overlapping Zone)
         ======================================================= */}
      {showCta && (
        <div
          style={{
            position: "absolute",
            bottom: isShort ? 155 : undefined,
            top: isShort ? undefined : 32,
            right: isShort ? 0 : 42,
            left: isShort ? 0 : undefined,
            display: "flex",
            justifyContent: "center",
            zIndex: 40,
            transform: `scale(${interpolate(ctaSpring, [0, 1], [0.82, 1])})`,
          }}
        >
          <div
            style={{
              padding: isShort ? "15px 30px" : "11px 22px",
              borderRadius: 999,
              backgroundColor: "rgba(7, 11, 20, 0.92)",
              border: `2.5px solid ${t.activeWordColor}`,
              boxShadow: "0 12px 30px rgba(0,229,255,0.28)",
              color: "#FFFFFF",
              fontSize: isShort ? 28 : 19,
              fontWeight: 900,
              letterSpacing: 1.1,
              textTransform: "uppercase",
              textAlign: "center",
              maxWidth: isShort ? "86%" : undefined,
            }}
          >
            {isShort ? (
              <>
                <span style={{ color: t.activeWordColor }}>LINK IN DESCRIPTION</span>
                {"  •  "}
                <span style={{ color: t.spotlightWordColor }}>ATTACHED VIDEO</span>
              </>
            ) : (
              <>
                <span style={{ color: t.spotlightWordColor }}>CLICKABLE LINK</span>
                {" IN DESCRIPTION BELOW"}
              </>
            )}
          </div>
        </div>
      )}
    </AbsoluteFill>
  );
};
"""


def write_remotion_project(remotion_dir: Path) -> None:
    src_dir = remotion_dir / "src"
    public_dir = remotion_dir / "public"
    src_dir.mkdir(parents=True, exist_ok=True)
    public_dir.mkdir(parents=True, exist_ok=True)

    (remotion_dir / "package.json").write_text(
        json.dumps(PACKAGE_JSON, indent=2) + "\n", encoding="utf-8"
    )
    (remotion_dir / "tsconfig.json").write_text(
        json.dumps(TSCONFIG_JSON, indent=2) + "\n", encoding="utf-8"
    )
    (remotion_dir / "remotion.config.ts").write_text(
        REMOTION_CONFIG_TS, encoding="utf-8"
    )
    (src_dir / "index.ts").write_text(INDEX_TS, encoding="utf-8")
    (src_dir / "Root.tsx").write_text(ROOT_TSX, encoding="utf-8")
    (src_dir / "KitchenVideo.tsx").write_text(KITCHEN_VIDEO_TSX, encoding="utf-8")
