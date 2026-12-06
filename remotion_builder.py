import json
from pathlib import Path

PACKAGE_JSON = {
    "name": "kitchen-remotion-studio",
    "version": "4.0.0",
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
  spotlightBgPrimary: "#0A1224",
  spotlightBgSecondary: "#050A14",
  lightLeakColor: "#00E5FF",
  hookAccentColor: "#4ADE80",
  baseZoomEnd: 1.04,
  microPunchZoomMax: 1.0,
  captionFontSize: 54,
  captionBottomPx: 295,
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
    captionFontSize: 34,
    captionBottomPx: 36,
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

const CLEAN_STROKE_SHORT = [
  "-3px -3px 0 #050810",
  "3px -3px 0 #050810",
  "-3px 3px 0 #050810",
  "3px 3px 0 #050810",
  "0px 6px 16px rgba(0,0,0,0.88)",
].join(", ");

const CLEAN_STROKE_LONG = [
  "-2px -2px 0 #050810",
  "2px -2px 0 #050810",
  "-2px 2px 0 #050810",
  "2px 2px 0 #050810",
  "0px 4px 12px rgba(0,0,0,0.88)",
].join(", ");

const CheckIcon: React.FC<{ color: string; size: number }> = ({ color, size }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none">
    <circle cx="12" cy="12" r="11" fill={color} fillOpacity="0.18" stroke={color} strokeWidth="2" />
    <path
      d="M7.5 12.5L10.5 15.5L16.5 9"
      stroke={color}
      strokeWidth="2.6"
      strokeLinecap="round"
      strokeLinejoin="round"
    />
  </svg>
);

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
    spotlightBgPrimary: theme?.spotlightBgPrimary || "#0A1224",
    spotlightBgSecondary: theme?.spotlightBgSecondary || "#050A14",
    lightLeakColor: theme?.lightLeakColor || "#00E5FF",
    hookAccentColor: theme?.hookAccentColor || "#4ADE80",
    baseZoomEnd: Math.min(theme?.baseZoomEnd ?? 1.04, 1.05),
    microPunchZoomMax: 1.0,
    captionFontSize: theme?.captionFontSize || (isShort ? 54 : 34),
    captionBottomPx: theme?.captionBottomPx ?? (isShort ? 295 : 36),
    calloutScale: theme?.calloutScale ?? 1.0,
    captionScale: theme?.captionScale ?? 1.0,
  };

  // 1) SILKY ONE-WAY CINEMA DRIFT (Zero jerky zoom-in/zoom-out)
  const cinemaDrift = interpolate(
    frame,
    [0, durationInFrames],
    [1.0, t.baseZoomEnd],
    { extrapolateRight: "clamp" }
  );

  // 2) SUBTLE DIAGONAL CYAN LIGHT-SWEEP (Only gentle editorial polish)
  let sweepOpacity = 0;
  for (const ft of (flashTimes || []).slice(0, 2)) {
    const dt = currentTime - ft;
    if (dt >= 0 && dt <= 0.45) {
      sweepOpacity = Math.max(
        sweepOpacity,
        interpolate(dt, [0, 0.12, 0.45], [0, 0.22, 0], {
          extrapolateLeft: "clamp",
          extrapolateRight: "clamp",
        })
      );
    }
  }

  // 3) SLEEK EDITORIAL INTRO CARD (0.3s -> 2.7s) — Safe Zone below raw clip title
  const introStart = Math.round(0.3 * fps);
  const introEnd = Math.round(2.7 * fps);
  const showIntro = frame >= introStart && frame <= introEnd;
  const introSpring = spring({
    frame: frame - introStart,
    fps,
    config: { damping: 16, stiffness: 160 },
  });
  const introOut = interpolate(frame, [introEnd - 10, introEnd], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  // 4) FLOATING GLASSMORPHIC FEATURE PILLS (No abrupt blue full-screen cut!)
  const beats = (spotlightBeats || []).filter((b) => b && b.label).slice(0, 3);
  const activeBeatIdx = beats.findIndex(
    (b) => currentTime >= b.start && currentTime <= b.end + 0.55
  );
  const activeBeat = activeBeatIdx >= 0 ? beats[activeBeatIdx] : null;
  const beatLocalFrame = activeBeat
    ? Math.max(0, Math.round((currentTime - activeBeat.start) * fps))
    : 0;
  const beatDurFrames = activeBeat
    ? Math.max(18, Math.round((activeBeat.end + 0.55 - activeBeat.start) * fps))
    : 45;
  const beatSpring = activeBeat
    ? spring({
        frame: beatLocalFrame,
        fps,
        config: { damping: 16, stiffness: 170 },
      })
    : 0;
  const beatOpacity = activeBeat
    ? interpolate(
        beatLocalFrame,
        [0, 6, Math.max(8, beatDurFrames - 8), beatDurFrames],
        [0, 1, 1, 0],
        { extrapolateLeft: "clamp", extrapolateRight: "clamp" }
      )
    : 0;

  // 5) END CTA PILL (Last 3.4s, dedicated safe zone between captions & bottom clip text)
  const ctaStartSec = Math.max(totalSec - 3.4, 1.5);
  const showCta = currentTime >= ctaStartSec;
  const ctaSpring = spring({
    frame: frame - Math.round(ctaStartSec * fps),
    fps,
    config: { damping: 16, stiffness: 160 },
  });

  // 6) CRISP SPACED ALL-CAPS CAPTIONS (Zero word sticking!)
  const safeChunks = chunks || [];
  const activeChunk = safeChunks.find(
    (ch) => currentTime >= ch.start && currentTime <= ch.end
  );
  const chunkIn = activeChunk
    ? spring({
        frame: Math.max(0, Math.round((currentTime - activeChunk.start) * fps)),
        fps,
        config: { damping: 18, stiffness: 220 },
      })
    : 1;

  // Top sleek progress bar
  const progressPct = interpolate(frame, [0, durationInFrames], [0, 100], {
    extrapolateRight: "clamp",
  });

  const videoSrc = staticFile(videoFile);
  const audioSrc = staticFile(audioFile);
  const computedCapFont = Math.round(t.captionFontSize * t.captionScale);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#060912",
        fontFamily: FONT_STACK,
        overflow: "hidden",
      }}
    >
      <style>{`@import url('https://fonts.googleapis.com/css2?family=Montserrat:wght@700;800;900&display=swap');`}</style>
      <Audio src={audioSrc} />

      {/* =======================================================
          1. CLEAN UNINTERRUPTED VIDEO LAYER (Silky 1.00 -> 1.04 Drift)
         ======================================================= */}
      {isShort || !sourceIsVertical ? (
        <AbsoluteFill style={{ overflow: "hidden" }}>
          <OffthreadVideo
            src={videoSrc}
            muted
            style={{
              width: "100%",
              height: "100%",
              objectFit: "cover",
              transform: `scale(${cinemaDrift})`,
              filter: "contrast(1.04) saturate(1.10)",
            }}
          />
          {/* Subtle bottom readability gradient only */}
          <div
            style={{
              position: "absolute",
              inset: 0,
              background: isShort
                ? "linear-gradient(180deg, rgba(6,9,18,0.18) 0%, rgba(6,9,18,0) 18%, rgba(6,9,18,0) 68%, rgba(6,9,18,0.58) 100%)"
                : "linear-gradient(180deg, rgba(6,9,18,0.15) 0%, rgba(6,9,18,0) 20%, rgba(6,9,18,0) 72%, rgba(6,9,18,0.68) 100%)",
            }}
          />
        </AbsoluteFill>
      ) : (
        /* 16:9 LONG VIDEO WITH VERTICAL SOURCE: Clean Editorial Studio Layout */
        <AbsoluteFill style={{ overflow: "hidden" }}>
          <OffthreadVideo
            src={videoSrc}
            muted
            style={{
              width: "100%",
              height: "100%",
              objectFit: "cover",
              transform: "scale(1.16)",
              filter: "blur(30px) brightness(0.38) saturate(1.2)",
            }}
          />
          <div
            style={{
              position: "absolute",
              inset: 0,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              paddingBottom: 56,
            }}
          >
            <div
              style={{
                height: 560,
                width: 326,
                borderRadius: 24,
                overflow: "hidden",
                border: "1.5px solid rgba(255,255,255,0.22)",
                boxShadow: "0 24px 60px rgba(0,0,0,0.65)",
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
                  transform: `scale(${cinemaDrift})`,
                  filter: "contrast(1.04) saturate(1.10)",
                }}
              />
            </div>
          </div>

          {/* Left Editorial Spec Panel for 16:9 */}
          <div
            style={{
              position: "absolute",
              left: 40,
              top: 58,
              width: 365,
              display: "flex",
              flexDirection: "column",
              gap: 14,
            }}
          >
            <div
              style={{
                display: "inline-flex",
                alignSelf: "flex-start",
                alignItems: "center",
                gap: 8,
                padding: "7px 16px",
                borderRadius: 999,
                backgroundColor: "rgba(10, 18, 36, 0.78)",
                border: `1.5px solid ${t.activeWordColor}`,
                color: t.activeWordColor,
                fontSize: 13,
                fontWeight: 800,
                letterSpacing: 1.5,
                textTransform: "uppercase",
              }}
            >
              <span
                style={{
                  width: 8,
                  height: 8,
                  borderRadius: "50%",
                  backgroundColor: t.activeWordColor,
                }}
              />
              {channelName}
            </div>
            <div
              style={{
                color: "#FFFFFF",
                fontSize: 28,
                fontWeight: 900,
                lineHeight: 1.18,
                textTransform: "uppercase",
                textShadow: CLEAN_STROKE_LONG,
              }}
            >
              {productName}
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 4 }}>
              {beats.map((b, idx) => {
                const isLit = idx === activeBeatIdx;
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
                        ? "rgba(0, 229, 255, 0.18)"
                        : "rgba(10, 16, 30, 0.72)",
                      border: isLit
                        ? `1.5px solid ${t.activeWordColor}`
                        : "1px solid rgba(255,255,255,0.14)",
                      color: "#FFFFFF",
                      fontSize: 16,
                      fontWeight: 800,
                      textTransform: "uppercase",
                      letterSpacing: 0.8,
                      transform: isLit ? "translateX(6px)" : "translateX(0px)",
                    }}
                  >
                    <CheckIcon
                      color={isLit ? t.activeWordColor : "#94A3B8"}
                      size={20}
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
              height: 130,
              background:
                "linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(0,0,0,0.82) 100%)",
            }}
          />
        </AbsoluteFill>
      )}

      {/* =======================================================
          2. SUBTLE EDITORIAL CYAN LIGHT-SWEEP
         ======================================================= */}
      {sweepOpacity > 0.01 && (
        <AbsoluteFill
          style={{
            pointerEvents: "none",
            opacity: sweepOpacity,
            background: `linear-gradient(125deg, rgba(0,229,255,0) 20%, ${t.lightLeakColor} 50%, rgba(0,229,255,0) 80%)`,
            mixBlendMode: "screen",
            zIndex: 18,
          }}
        />
      )}

      {/* =======================================================
          3. TOP SLEEK PROGRESS BAR
         ======================================================= */}
      <div
        style={{
          position: "absolute",
          top: 0,
          left: 0,
          right: 0,
          height: isShort ? 7 : 5,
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
          4. SLEEK FROSTED-GLASS EDITORIAL INTRO CARD (0.3s -> 2.7s)
             Placed safely BELOW raw Amazon top titles (no overlap!)
         ======================================================= */}
      {showIntro && (isShort || !sourceIsVertical) && (
        <div
          style={{
            position: "absolute",
            top: isShort ? 260 : 34,
            left: isShort ? 44 : 40,
            zIndex: 30,
            opacity: introOut,
            transform: `translateX(${interpolate(introSpring, [0, 1], [-48, 0])}px)`,
          }}
        >
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 14,
              padding: isShort ? "14px 24px" : "10px 18px",
              borderRadius: 18,
              backgroundColor: "rgba(8, 13, 26, 0.78)",
              backdropFilter: "blur(14px)",
              border: `1.5px solid ${hasRealPrice ? t.hookAccentColor : t.activeWordColor}`,
              boxShadow: "0 14px 36px rgba(0,0,0,0.45)",
            }}
          >
            <div
              style={{
                width: 6,
                height: isShort ? 44 : 30,
                borderRadius: 4,
                backgroundColor: hasRealPrice ? t.hookAccentColor : t.activeWordColor,
              }}
            />
            <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
              <span
                style={{
                  color: hasRealPrice ? t.hookAccentColor : t.activeWordColor,
                  fontSize: Math.round((isShort ? 20 : 13) * t.calloutScale),
                  fontWeight: 900,
                  letterSpacing: 1.6,
                  textTransform: "uppercase",
                }}
              >
                {hookAccent}
              </span>
              <span
                style={{
                  color: "#FFFFFF",
                  fontSize: Math.round((isShort ? 26 : 17) * t.calloutScale),
                  fontWeight: 800,
                  letterSpacing: 0.4,
                  textTransform: "uppercase",
                  maxWidth: isShort ? 520 : 340,
                  whiteSpace: "nowrap",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                }}
              >
                {productName}
              </span>
            </div>
          </div>
        </div>
      )}

      {/* =======================================================
          5. FLOATING GLASSMORPHIC FEATURE PILLS (Clean & Engaging)
             Alternates left/right in upper-mid safe zone (never blocks product)
         ======================================================= */}
      {activeBeat && (isShort || !sourceIsVertical) && (
        <div
          style={{
            position: "absolute",
            top: isShort ? 260 : 34,
            left: isShort ? (activeBeatIdx % 2 === 0 ? 44 : undefined) : undefined,
            right: isShort ? (activeBeatIdx % 2 === 1 ? 44 : undefined) : 40,
            zIndex: 32,
            opacity: beatOpacity,
            transform: `translateY(${interpolate(beatSpring, [0, 1], [-18, 0])}px) scale(${interpolate(beatSpring, [0, 1], [0.94, 1])})`,
          }}
        >
          <div
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: isShort ? 14 : 10,
              padding: isShort ? "14px 26px" : "10px 20px",
              borderRadius: 999,
              backgroundColor: "rgba(8, 13, 26, 0.80)",
              backdropFilter: "blur(14px)",
              border: `2px solid ${t.spotlightWordColor}`,
              boxShadow: "0 14px 36px rgba(0,0,0,0.48)",
            }}
          >
            <CheckIcon color={t.spotlightWordColor} size={isShort ? 34 : 22} />
            <span
              style={{
                color: "#FFFFFF",
                fontSize: Math.round((isShort ? 32 : 20) * t.calloutScale),
                fontWeight: 900,
                letterSpacing: 1.3,
                textTransform: "uppercase",
              }}
            >
              {activeBeat.label}
            </span>
          </div>
        </div>
      )}

      {/* =======================================================
          6. CRISP SPACED ALL-CAPS CAPTIONS (Zero Word Sticking!)
         ======================================================= */}
      {activeChunk && (
        <div
          style={{
            position: "absolute",
            left: 0,
            right: 0,
            bottom: t.captionBottomPx,
            display: "flex",
            justifyContent: "center",
            padding: isShort ? "0 64px" : "0 88px",
            zIndex: 36,
          }}
        >
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              justifyContent: "center",
              alignItems: "baseline",
              columnGap: isShort ? 20 : 13,
              rowGap: isShort ? 10 : 6,
              maxWidth: "92%",
              transform: `scale(${interpolate(chunkIn, [0, 1], [0.96, 1])})`,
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
                    lineHeight: 1.15,
                    textTransform: "uppercase",
                    letterSpacing: 0.8,
                    padding: "0 3px",
                    color: isSpoken ? activeColor : "#FFFFFF",
                    transform: isSpoken ? "scale(1.05)" : "scale(1)",
                    display: "inline-block",
                    textShadow: isShort ? CLEAN_STROKE_SHORT : CLEAN_STROKE_LONG,
                    WebkitTextStroke: isShort ? "2px #050810" : "1.2px #050810",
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
          7. CLEAN END CTA PILL (Dedicated Non-Overlapping Zone)
         ======================================================= */}
      {showCta && (
        <div
          style={{
            position: "absolute",
            bottom: isShort ? 168 : undefined,
            top: isShort ? undefined : 32,
            right: isShort ? 0 : 40,
            left: isShort ? 0 : undefined,
            display: "flex",
            justifyContent: "center",
            zIndex: 40,
            transform: `scale(${interpolate(ctaSpring, [0, 1], [0.9, 1])})`,
          }}
        >
          <div
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 10,
              padding: isShort ? "13px 28px" : "10px 20px",
              borderRadius: 999,
              backgroundColor: "rgba(8, 13, 26, 0.90)",
              backdropFilter: "blur(12px)",
              border: `2px solid ${t.activeWordColor}`,
              boxShadow: "0 10px 28px rgba(0,229,255,0.25)",
              color: "#FFFFFF",
              fontSize: isShort ? 25 : 17,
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
                <span style={{ opacity: 0.5 }}>•</span>
                <span style={{ color: t.spotlightWordColor }}>ATTACHED VIDEO</span>
              </>
            ) : (
              <>
                <span style={{ color: t.spotlightWordColor }}>CLICKABLE LINK</span>
                <span>IN DESCRIPTION BELOW</span>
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
