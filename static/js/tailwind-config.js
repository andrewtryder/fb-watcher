/* ==========================================================================
   Tailwind CSS Runtime Configuration
   ========================================================================== */

tailwind.config = {
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        "on-primary-fixed-variant": "#5a00c6",
        "surface-container-high": "#2c2833",
        "on-secondary-fixed": "#1b1c1b",
        "surface": "#12131A",
        "secondary-fixed": "#e4e2e1",
        "outline-variant": "#4a4455",
        "secondary": "#c8c6c5",
        "on-surface-variant": "#ccc3d8",
        "error": "#FFB4AB",
        "surface-container-lowest": "#0C0E14",
        "primary-fixed": "#eaddff",
        "surface-bright": "#3c3742",
        "inverse-surface": "#e8dfee",
        "surface-dim": "#15121b",
        "primary-container": "#7c3aed",
        "on-surface": "#e8dfee",
        "on-secondary-container": "#b6b5b4",
        "tertiary-fixed-dim": "#ffb784",
        "on-tertiary": "#4f2500",
        "secondary-container": "#474746",
        "on-error-container": "#ffdad6",
        "on-primary-fixed": "#25005a",
        "surface-container-highest": "#37333e",
        "on-background": "#e8dfee",
        "on-primary": "#3f008e",
        "surface-container": "#221e28",
        "tertiary-container": "#a15100",
        "surface-container-low": "#1d1a24",
        "surface-variant": "#37333e",
        "primary-fixed-dim": "#d2bbff",
        "on-secondary-fixed-variant": "#474746",
        "on-tertiary-fixed": "#301400",
        "on-tertiary-fixed-variant": "#713700",
        "primary": "#d2bbff",
        "inverse-primary": "#732ee4",
        "outline": "#27272A",
        "on-secondary": "#303030",
        "tertiary": "#ffb784",
        "tertiary-fixed": "#ffdcc6",
        "on-tertiary-container": "#ffe0cd",
        "on-error": "#690005",
        "error-container": "#93000a",
        "surface-tint": "#d2bbff",
        "secondary-fixed-dim": "#c8c6c5",
        "on-primary-container": "#ede0ff",
        "inverse-on-surface": "#332f39",
        "background": "#15121b"
      },
      borderRadius: {
        DEFAULT: "0.125rem",
        lg: "0.25rem",
        xl: "0.5rem",
        full: "0.75rem"
      },
      spacing: {
        "container-padding": "32px",
        "sidebar-width": "240px",
        "stack-md": "16px",
        "base": "4px",
        "gutter": "16px",
        "stack-lg": "32px",
        "stack-sm": "8px"
      },
      fontFamily: {
        "label-md": ["JetBrains Mono"],
        "headline-lg": ["Geist"],
        "headline-md": ["Geist"],
        "body-md": ["Geist"],
        "code": ["JetBrains Mono"],
        "headline-sm": ["Geist"],
        "body-lg": ["Geist"]
      },
      fontSize: {
        "label-md": ["12px", { lineHeight: "16px", letterSpacing: "0.02em", fontWeight: "500" }],
        "headline-lg": ["32px", { lineHeight: "40px", letterSpacing: "-0.02em", fontWeight: "600" }],
        "headline-md": ["24px", { lineHeight: "32px", letterSpacing: "-0.01em", fontWeight: "600" }],
        "body-md": ["14px", { lineHeight: "20px", fontWeight: "400" }],
        "code": ["13px", { lineHeight: "20px", fontWeight: "400" }],
        "headline-sm": ["18px", { lineHeight: "24px", fontWeight: "600" }],
        "body-lg": ["16px", { lineHeight: "24px", fontWeight: "400" }]
      }
    }
  }
};
