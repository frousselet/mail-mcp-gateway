"""The stylesheet and the script, served as real assets rather than inlined.

Keeping them out of the HTML buys three things: the pages carry no inline
``style`` or ``on*`` attribute, so a strict Content-Security-Policy can forbid
both; the browser caches them; and the design tokens live in one place instead
of being sprinkled through f-strings.

No build step, no dependency: these are Python strings served by Python routes,
plus the two typefaces, which ship as files beside this module (``fonts/``, SIL
Open Font License). Every version is the hash of the content, so a changed asset
busts the cache by itself.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

APP_CSS = """
/* A control room for the agents that use your mail: a side bar to move
   around, tiles that each answer one question, and the answer drawn before
   it is written (a bar, a dot), with words kept to labels.
   Inter is set throughout, with tabular figures so that columns of numbers
   and times line up; identifiers people copy by eye (tool names, arguments)
   are set in Atkinson Hyperlegible Mono, drawn to keep 0/O, 1/l/I apart. */

/* ---------------------------------------------------------------- tokens */
:root {
  color-scheme: light dark;
  --font: "Inter", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  --mono: "Atkinson Hyperlegible Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;

  /* Body text at 16px, the browsers' default and the size type guides keep
     for reading; functional text (labels, captions) no smaller than 13px. */
  --t-xs: .8125rem; --t-sm: .875rem; --t-base: 1rem; --t-md: 1.125rem;
  --t-lg: 1.25rem; --t-xl: 1.5rem; --t-2xl: 1.75rem; --t-3xl: 2.25rem;
  --lh: 1.5; --lh-tight: 1.15;

  --s1: .25rem; --s2: .5rem; --s3: .75rem; --s4: 1rem;
  --s5: 1.5rem; --s6: 2rem; --s7: 3rem; --s8: 4rem;

  --r-card: 12px; --r-ctl: 8px; --r-chip: 999px; --r-sm: 6px;
  --rail: 6.75rem;

  /* Neutral grays with a blue accent: text inks measured against white and
     the page background (ink 17.6:1, ink-2 7.9:1, ink-3 5.4:1 / 4.9:1), all
     over the 4.5:1 of WCAG 1.4.3. */
  --bg: #f6f7f9; --surface: #ffffff; --surface-2: #f7f8f9; --surface-3: #eef0f2;
  --line: #e4e6e9; --line-2: #cdd1d6;
  /* The edge of a box to type in: 3:1 on white (WCAG 1.4.11). */
  --field-line: #8b929b;
  --ink: #16191d; --ink-2: #4b525b; --ink-3: #646b75;
  --accent: #1b64be; --accent-hover: #1757ac; --accent-ink: #ffffff;
  --accent-soft: #1b64be14; --accent-soft-2: #1b64be29;
  --good: #11875a; --good-soft: #11875a1a;
  --warn: #9a5b00; --warn-soft: #e8920a21;
  --bad: #c8372d; --bad-soft: #e0453a1c;
  --focus: #1b64be;
  --shadow: 0 1px 2px #16191d0d;
  --shadow-pop: 0 2px 4px #16191d0f, 0 12px 28px -8px #16191d2e;
  /* Chart marks, run through the palette validator against #ffffff: both in
     the lightness band, separated for the three colour blindnesses. The
     orange stays under 3:1, so every chart that uses it also names it. */
  --chart-1: #257de0; --chart-alert: #f47230;
  /* One blue from light to dark, for amounts (days, sizes of words). */
  --seq-1: #d6e7fb; --seq-2: #a6cbf5; --seq-3: #6ba7ec; --seq-4: #2f7fd9; --seq-5: #1b5aa6;
}
/* Atkinson Hyperlegible Mono has no Vietnamese letters (ạ, ộ, ữ...): on a
   Vietnamese page one identifier would mix two typefaces, so the system's
   own monospace takes it whole. */
:root:lang(vi) {
  --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Noto Sans Mono", monospace;
}
/* Japanese keeps Inter for Latin letters and digits, then the system's
   Japanese face. */
:root:lang(ja) {
  --font: "Inter", "Hiragino Sans", "Hiragino Kaku Gothic ProN",
    "Yu Gothic UI", Meiryo, "Noto Sans JP", system-ui, sans-serif;
}
/* Chinese, Korean, Arabic and Hindi the same way: Inter for Latin letters
   and digits, then the system's face for the script. */
:root:lang(zh-Hans) {
  --font: "Inter", "PingFang SC", "Microsoft YaHei", "Noto Sans SC",
    "Noto Sans CJK SC", system-ui, sans-serif;
}
:root:lang(zh-Hant) {
  --font: "Inter", "PingFang TC", "Microsoft JhengHei", "Noto Sans TC",
    "Noto Sans CJK TC", system-ui, sans-serif;
}
:root:lang(ko) {
  --font: "Inter", "Apple SD Gothic Neo", "Malgun Gothic", "Noto Sans KR",
    "Noto Sans CJK KR", system-ui, sans-serif;
}
:root:lang(ar) {
  --font: "Inter", "Geeza Pro", "Segoe UI", "Noto Sans Arabic", Tahoma,
    system-ui, sans-serif;
}
:root:lang(hi) {
  --font: "Inter", "Kohinoor Devanagari", "Nirmala UI",
    "Noto Sans Devanagari", system-ui, sans-serif;
}
/* Spaced letters break the joins of Arabic script. */
:root:lang(ar) body * { letter-spacing: 0 !important; }
/* A setting that is one choice and its button, side by side. */
.inline-form { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s2); }
.inline-form select { width: auto; min-width: 14rem; max-width: 100%; }
.inline-form input[type="text"] { flex: 0 1 22rem; width: auto; min-width: 0; }
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0f1113; --surface: #17191c; --surface-2: #1d2024; --surface-3: #25292e;
    --line: #2a2e33; --line-2: #3b4148;
    --field-line: #6b737d;
    --ink: #eceef1; --ink-2: #aab0b8; --ink-3: #8e959f;
    --accent: #6aabf1; --accent-hover: #8dbff5; --accent-ink: #0f1113;
    --accent-soft: #6aabf11f; --accent-soft-2: #6aabf138;
    --good: #45d39b; --good-soft: #45d39b1f;
    --warn: #f3b04c; --warn-soft: #f3b04c1f;
    --bad: #ff7a6e; --bad-soft: #ff7a6e22;
    --focus: #8dbff5;
    --shadow: 0 1px 0 #ffffff06 inset;
    --shadow-pop: 0 16px 40px -12px #000000cc;
    /* Selected for the dark surface, not flipped: validated against #17191c,
       both inside the dark lightness band. */
    --chart-1: #338ced; --chart-alert: #e76624;
    --seq-1: #1d3350; --seq-2: #1f4f86; --seq-3: #2a6fc0; --seq-4: #4f97ea; --seq-5: #9cc6f6;
  }
}

/* ----------------------------------------------------------------- base */
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; min-height: 100vh; background: var(--bg); color: var(--ink);
  font-family: var(--font); font-size: var(--t-base); line-height: var(--lh);
  -webkit-font-smoothing: antialiased; text-rendering: optimizeLegibility;
  font-variant-numeric: tabular-nums;
}
h1 {
  font-size: var(--t-2xl); line-height: var(--lh-tight); font-weight: 650;
  letter-spacing: -.025em; margin: 0; text-wrap: balance;
}
h2 { font-size: var(--t-lg); line-height: 1.25; font-weight: 600; letter-spacing: -.015em; margin: var(--s6) 0 var(--s3); }
h3 { font-size: var(--t-base); line-height: 1.3; font-weight: 600; margin: 0; }
p { margin: 0 0 var(--s3); }
a { color: var(--accent); text-decoration: none; }
a:hover { color: var(--accent-hover); text-decoration: underline; text-underline-offset: .2em; }
strong, b { font-weight: 600; }
code, .mono { font-family: var(--mono); font-size: .9em; overflow-wrap: anywhere; }
code {
  background: var(--surface-2); border: 1px solid var(--line);
  padding: .08rem .38rem; border-radius: var(--r-sm);
}
pre.script {
  margin: 0; padding: var(--s4); background: var(--surface-2); border: 1px solid var(--line);
  border-radius: var(--r-ctl); overflow-x: auto; white-space: pre-wrap;
  line-height: var(--lh); tab-size: 4;
}
.muted { color: var(--ink-2); }
.small-text { font-size: var(--t-sm); }
.block { display: block; }
.sr-only {
  position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
  overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0;
}
.skip {
  position: absolute; inset-inline-start: -9999px; top: var(--s2); z-index: 50;
  background: var(--surface); color: var(--ink); padding: var(--s2) var(--s3);
  border: 2px solid var(--focus); border-radius: var(--r-ctl);
}
.skip:focus { inset-inline-start: var(--s4); }
:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
.danger:focus-visible { outline-color: var(--bad); }
hr { border: 0; border-top: 1px solid var(--line); margin: var(--s5) 0; }
[hidden] { display: none !important; }

/* Icons: Lucide strokes, coloured by the text around them. */
.i {
  width: 1.15em; height: 1.15em; flex: none; vertical-align: -.2em;
  fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round;
}
/* An icon in a tinted tile, the way each tile and row says what it is about. */
.ico {
  display: inline-grid; place-items: center; flex: none;
  width: 2.25rem; height: 2.25rem; border-radius: 11px;
  background: var(--accent-soft); color: var(--accent);
}
.ico .i { width: 1.15rem; height: 1.15rem; }
.ico.sm { width: 1.85rem; height: 1.85rem; border-radius: 9px; }
.ico.sm .i { width: 1rem; height: 1rem; }
.ico.lg { width: 3rem; height: 3rem; border-radius: 14px; }
.ico.lg .i { width: 1.5rem; height: 1.5rem; }
.tone-good { color: var(--good); }
.tone-warn { color: var(--warn); }
.tone-bad { color: var(--bad); }
.tone-idle { color: var(--ink-3); }
.ico.tone-good { background: var(--good-soft); }
.ico.tone-warn { background: var(--warn-soft); }
.ico.tone-bad { background: var(--bad-soft); }
.ico.tone-idle { background: var(--surface-3); color: var(--ink-2); }

/* A person or an account: its initials on a tint of a colour picked from
   its name, the letters in the colour itself. */
.avatar {
  --hue: var(--accent);
  display: inline-grid; place-items: center; flex: none;
  width: 2.1rem; height: 2.1rem; border-radius: 50%;
  font-size: .75rem; font-weight: 600; letter-spacing: .01em;
  color: var(--hue); background: color-mix(in srgb, var(--hue) 13%, var(--surface));
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--hue) 18%, transparent);
}
.avatar.sm { width: 1.6rem; height: 1.6rem; font-size: .625rem; }
.avatar.lg { width: 3rem; height: 3rem; font-size: 1rem; }
.hue0 { --hue: #1d4ed8; } .hue1 { --hue: #0f766e; } .hue2 { --hue: #c2410c; }
.hue3 { --hue: #0369a1; } .hue4 { --hue: #be123c; } .hue5 { --hue: #15803d; }
.hue6 { --hue: #b45309; } .hue7 { --hue: #475569; }
@media (prefers-color-scheme: dark) {
  .avatar {
    color: color-mix(in srgb, var(--hue) 45%, #ffffff);
    background: color-mix(in srgb, var(--hue) 28%, var(--surface));
  }
}

/* ---------------------------------------------------------------- shell */
/* A side bar the height of the window, on the starting side (left, right in
   Arabic): the product, the sections, then whoever is signed in. From
   1200 px each section is a row, its icon then its name; from 600 px the bar
   narrows to a rail with the name under the icon (Material 3 navigation
   rail, a label on every item); under 600 px (Material's compact width) the
   sections move to a bar docked at the bottom, where a thumb reaches them. */
/* The bar's surface and its edge are painted on the whole column, so they
   run to the foot of a long page while the bar itself stays in view. */
.app {
  --side: 14rem; display: grid; grid-template-columns: var(--side) minmax(0, 1fr); min-height: 100vh;
  background: linear-gradient(to right, var(--surface) calc(var(--side) - 1px),
    var(--line) calc(var(--side) - 1px) var(--side), var(--bg) var(--side));
}
[dir="rtl"] .app {
  background: linear-gradient(to left, var(--surface) calc(var(--side) - 1px),
    var(--line) calc(var(--side) - 1px) var(--side), var(--bg) var(--side));
}
.side {
  position: sticky; top: 0; z-index: 20; height: 100vh; min-width: 0;
  display: flex; flex-direction: column; gap: var(--s5);
  padding: var(--s4) var(--s3);
}
.brand {
  display: inline-flex; align-items: center; gap: .65rem; min-width: 0;
  padding: .4rem .55rem; color: var(--ink); text-decoration: none;
  font-size: var(--t-sm); font-weight: 650; letter-spacing: -.01em; line-height: 1.2; white-space: nowrap;
}
.brand:hover { color: var(--ink); text-decoration: none; }
.brand > span { overflow: hidden; text-overflow: ellipsis; }
.mark {
  width: 2.3rem; height: 1.35rem; flex: none; color: var(--accent);
  fill: none; stroke: currentColor; stroke-linecap: round;
}
nav.main { display: flex; flex-direction: column; gap: 2px; }
nav.main a {
  display: flex; align-items: center; gap: .7rem; min-height: 2.5rem;
  padding: .45rem .7rem; border-radius: var(--r-ctl);
  color: var(--ink-2); font-size: var(--t-sm); font-weight: 500; line-height: 1.2; text-decoration: none;
}
nav.main a .i { width: 1.15rem; height: 1.15rem; }
nav.main a:hover { background: var(--surface-2); color: var(--ink); text-decoration: none; }
nav.main a[aria-current="page"] { background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.side-foot { margin-top: auto; padding-top: var(--s3); border-top: 1px solid var(--line); }
.who { display: flex; align-items: center; color: var(--ink-2); font-size: var(--t-sm); min-width: 0; }
.side > .user-menu { display: none; }
/* The user menu: the face and the name, opening onto passkeys, the
   language and sign-out. */
.user-menu { position: relative; border: 0; border-radius: 0; background: none; padding: 0; margin: 0; }
.user-menu[open] { padding-bottom: 0; }
.user-menu > summary {
  display: flex; align-items: center; gap: .65rem; min-height: 2.75rem; padding: .35rem .55rem;
  border-radius: var(--r-ctl); cursor: pointer; list-style: none;
  color: var(--ink); font-size: var(--t-sm); font-weight: 500;
}
.user-menu > summary:hover, .user-menu[open] > summary { background: var(--surface-2); }
.user-menu > summary::before { display: none; }
.user-menu > summary::-webkit-details-marker { display: none; }
.user-menu > summary > .i { width: 1rem; height: 1rem; color: var(--ink-3); margin-inline-start: auto; }
.user-menu > summary .avatar { width: 1.85rem; height: 1.85rem; font-size: .6875rem; }
.who-email { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.menu {
  position: absolute; z-index: 40; inset-inline-start: 0; bottom: calc(100% + 6px); width: max(100%, 15rem);
  display: flex; flex-direction: column; gap: 2px; padding: var(--s2);
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card); box-shadow: var(--shadow-pop);
}
.menu-who { margin: 0 0 var(--s1); padding: var(--s1) var(--s3) var(--s2); color: var(--ink-3); font-size: var(--t-xs); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; border-bottom: 1px solid var(--line); }
.menu a, .menu .menu-item {
  display: flex; align-items: center; justify-content: flex-start; gap: var(--s3); width: 100%; min-height: 2.5rem; padding: .45rem var(--s3);
  border: 0; border-radius: var(--r-sm); background: none; box-shadow: none;
  color: var(--ink); font: inherit; font-size: var(--t-sm); font-weight: 500; text-align: start; text-decoration: none; cursor: pointer;
}
.menu a:hover, .menu .menu-item:hover { background: var(--surface-2); color: var(--ink); text-decoration: none; }
.menu a[aria-current="page"] { color: var(--accent); background: var(--accent-soft); }
.menu .menu-item { color: var(--bad); }
.menu .menu-item:hover { background: var(--bad-soft); color: var(--bad); }
.menu .i { width: 1.05rem; height: 1.05rem; }
.menu form { margin: 0; }
form.inline { display: inline; margin: 0; }
.icon-btn {
  display: inline-grid; place-items: center; width: 2.5rem; height: 2.5rem; min-height: 0;
  padding: 0; border-radius: var(--r-ctl); border: 1px solid transparent;
  background: transparent; color: var(--ink-2); cursor: pointer;
}
.icon-btn:hover { background: var(--surface-2); color: var(--ink); border-color: var(--line); }
.icon-btn .i { width: 1.15rem; height: 1.15rem; }
button.linklike {
  background: none; border: 0; padding: 0; min-height: 0; font: inherit; font-weight: 600;
  color: var(--accent); cursor: pointer;
}
button.linklike:hover { background: none; color: var(--accent-hover); text-decoration: underline; }
.shell { width: 100%; max-width: 78rem; margin: 0 auto; padding: var(--s6) var(--s6) var(--s8); min-width: 0; }
.shell-wide { max-width: 86rem; }
/* Medium widths (600 to 1200 px, a tablet or half a screen): a rail, and
   less margin. */
@media (max-width: 74.99rem) {
  .app { --side: 5.75rem; }
  .side { align-items: stretch; padding-inline: var(--s2); }
  .brand { justify-content: center; padding-inline: 0; }
  .brand > span { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
  nav.main a {
    flex-direction: column; gap: .25rem; padding: .55rem .2rem .5rem;
    /* 12 px, the label size of Material's rail and bar. */
    font-size: .75rem; text-align: center; overflow-wrap: break-word; text-wrap: balance;
  }
  nav.main a .i { width: 1.3rem; height: 1.3rem; }
  .side-foot .user-menu > summary { justify-content: center; padding-inline: 0; }
  .side-foot .who-email, .side-foot .user-menu > summary > .i { display: none; }
  .side-foot .menu { inset-inline-start: calc(100% + 10px); bottom: 0; width: 15rem; }
  .shell { padding-inline: var(--s5); }
}
/* A big screen: the wide pages take the width, up to 2560 px, and lay their
   tiles out in more columns (.xl-* below) instead of stretching them. */
@media (min-width: 100rem) {
  .app { --side: 15rem; }
  .shell { max-width: 88rem; padding-inline: var(--s7); }
  .shell-wide { max-width: 160rem; }
}

@media (max-width: 37.49rem) {
  /* On a phone: the mark and the face on top, and the sections in a bar
     docked at the bottom, labelled, opaque (a see-through bar lets the page
     show behind its labels). */
  .app, [dir="rtl"] .app { grid-template-columns: minmax(0, 1fr); background: var(--bg); }
  .side {
    position: static; height: auto; flex-direction: row; align-items: center; gap: var(--s3);
    padding: var(--s3) var(--s4); background: var(--surface); border-bottom: 1px solid var(--line);
  }
  .brand { padding-inline: 0; }
  .brand > span { position: static; width: auto; height: auto; overflow: visible; clip: auto; }
  .mark { width: 2.2rem; height: 1.3rem; }
  nav.main {
    position: fixed; z-index: 30; inset-inline: 0; bottom: 0;
    flex-direction: row; gap: 0; padding: .3rem .25rem calc(.3rem + env(safe-area-inset-bottom));
    border-top: 1px solid var(--line); background: var(--surface); box-shadow: 0 -4px 16px -12px #00000040;
  }
  nav.main a {
    flex: 1 1 0; min-width: 0; flex-direction: column; gap: .2rem; padding: .4rem .1rem .35rem;
    font-size: .75rem; text-align: center; overflow-wrap: break-word; text-wrap: balance;
  }
  nav.main a .i { width: 1.35rem; height: 1.35rem; }
  .side-foot { display: none; }
  .side > .user-menu { display: block; margin-inline-start: auto; }
  .side > .user-menu > summary { padding: 0; min-height: 2.75rem; }
  .side > .user-menu .who-email, .side > .user-menu > summary > .i { display: none; }
  .side > .user-menu > summary .avatar { width: 2.1rem; height: 2.1rem; }
  .side > .user-menu > summary:hover, .side > .user-menu[open] > summary { background: none; }
  .menu { inset-inline-start: auto; inset-inline-end: 0; top: calc(100% + 8px); bottom: auto; }
  .shell { padding: var(--s4) var(--s4) calc(var(--s8) + 3rem); }
}

/* Signed out: one card in the middle of the canvas. */
.outside .app, [dir="rtl"] .outside .app { display: block; background: none; }
.outside .side {
  position: static; height: auto; flex-direction: row; justify-content: center;
  border: 0; background: transparent; padding: var(--s7) var(--s4) var(--s5);
}
.outside .brand { font-size: var(--t-md); }
.outside .brand > span { position: static; width: auto; height: auto; overflow: visible; clip: auto; }
.outside .mark { width: 2.75rem; height: 1.6rem; }
.outside .shell { max-width: 30rem; padding-top: 0; }
.outside main {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card);
  padding: var(--s6); box-shadow: var(--shadow);
}
.outside main .sheet { border: 0; padding: 0; margin: var(--s4) 0 0; background: none; box-shadow: none; }
.outside main > :last-child { margin-bottom: 0; }
.outside main .sheet + p { margin-top: var(--s4); }
.outside main .form-foot:first-child { margin-top: 0; }
.outside .page-head { margin-bottom: var(--s4); }
.outside h1 { font-size: var(--t-xl); }
@media (max-width: 30rem) { .outside main { padding: var(--s5); } }

/* ----------------------------------------------------------- page parts */
.page-head {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: var(--s3) var(--s5); margin: 0 0 var(--s5);
}
.page-head h1 { display: flex; align-items: center; gap: var(--s3); }
.lead { color: var(--ink-2); margin: calc(-1 * var(--s3)) 0 var(--s5); }

.crumbs { margin: 0 0 var(--s2); font-size: var(--t-sm); }
.crumbs ol { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: var(--s1) 0; }
.crumbs li { display: inline-flex; align-items: center; color: var(--ink-3); min-width: 0; }
.crumbs li + li::before {
  content: ""; width: .4rem; height: .4rem; margin-block: 0; margin-inline: var(--s2) var(--s3);
  border-top: 1.5px solid var(--ink-3); border-right: 1.5px solid var(--ink-3);
  transform: rotate(45deg); flex: none;
}
[dir="rtl"] .crumbs li + li::before { transform: rotate(-135deg); }
.crumbs a { color: var(--ink-2); font-weight: 550; }
.crumbs [aria-current] { color: var(--ink-3); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* The index of a long page: it stays in view, and marks the section on screen. */
.jump {
  position: sticky; top: 0; z-index: 5; display: flex; gap: var(--s1);
  margin: 0 0 var(--s4); padding: var(--s2) 0;
  background: color-mix(in srgb, var(--bg) 88%, transparent);
  -webkit-backdrop-filter: blur(12px); backdrop-filter: blur(12px);
  overflow-x: auto; scrollbar-width: none;
}
@media (max-width: 37.49rem) { .jump { top: 0; } }
.jump a {
  flex: none; padding: .35rem .85rem; border-radius: var(--r-chip);
  color: var(--ink-2); font-size: var(--t-sm); font-weight: 600; text-decoration: none;
  white-space: nowrap; border: 1px solid var(--line); background: var(--surface);
}
.jump a:hover { color: var(--ink); text-decoration: none; border-color: var(--line-2); }
.jump a[aria-current="true"] { color: var(--accent-ink); border-color: var(--accent); background: var(--accent); }
.jump + .part { margin-top: var(--s4); }
[id] { scroll-margin-top: 8rem; }
.section-head {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: var(--s2) var(--s4); margin: var(--s6) 0 var(--s3);
}
.section-head h2 { margin: 0; }
.sheet, .card {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card);
  padding: var(--s5); margin-bottom: var(--s4); box-shadow: var(--shadow);
}
.sheet > :last-child, .card > :last-child { margin-bottom: 0; }
.sheet-head {
  display: flex; flex-wrap: wrap; gap: var(--s2) var(--s4);
  align-items: center; justify-content: space-between; margin-bottom: var(--s4);
}
.sheet-head h2, .sheet-head h3 { margin: 0; display: flex; align-items: center; gap: var(--s3); }
.kv { margin: 0; }
.kv dt { color: var(--ink-3); font-size: var(--t-xs); font-weight: 600; }
.kv dd { margin: 0 0 var(--s3); }

/* -------------------------------------------------------------- buttons */
button, .btn {
  display: inline-flex; align-items: center; justify-content: center; gap: .45rem;
  min-height: 2.5rem; padding: .5rem 1rem; margin: 0;
  font: inherit; font-size: var(--t-base); font-weight: 600; line-height: 1.2;
  text-decoration: none; cursor: pointer;
  border: 1px solid var(--accent); border-radius: var(--r-ctl);
  background: var(--accent); color: var(--accent-ink);
  box-shadow: 0 1px 2px #16191d1f;
}
button:hover, .btn:hover { background: var(--accent-hover); border-color: var(--accent-hover); color: var(--accent-ink); text-decoration: none; }
button:active, .btn:active { transform: translateY(1px); }
button .i, .btn .i { width: 1.05rem; height: 1.05rem; }
.secondary { background: var(--surface); color: var(--ink); border-color: var(--line-2); box-shadow: none; }
.secondary:hover { background: var(--surface-2); color: var(--ink); border-color: var(--ink-3); }
.danger { background: var(--surface); color: var(--bad); border-color: var(--bad); box-shadow: none; }
.danger:hover { background: var(--bad-soft); color: var(--bad); border-color: var(--bad); }
button:disabled, .btn[aria-disabled="true"] { opacity: .5; cursor: not-allowed; transform: none; }
.small { min-height: 2.1rem; padding: .3rem .75rem; font-size: var(--t-sm); white-space: nowrap; }
.danger.quiet { border-color: transparent; background: transparent; }
.danger.quiet:hover, .danger.quiet:focus-visible { border-color: var(--bad-soft); background: var(--bad-soft); }
.secondary.quiet { border-color: transparent; background: transparent; color: var(--ink-2); }
.secondary.quiet:hover { border-color: var(--line); background: var(--surface-2); color: var(--ink); }
@media (pointer: coarse) { button.small, .btn.small { min-height: 2.75rem; padding-inline: .9rem; } }
.actions { display: flex; flex-wrap: wrap; gap: var(--s2); align-items: center; }
.actions form { margin: 0; }
.actions .push { margin-inline-start: auto; }
.actions + p { margin-top: var(--s4); }
td .actions { flex-wrap: nowrap; justify-content: flex-end; }
@media (max-width: 37.49rem) {
  td .actions { justify-content: flex-start; flex-wrap: wrap; }
  .actions .push { margin-inline-start: 0; }
}

/* ------------------------------------------------------- status pills */
.badge {
  display: inline-flex; align-items: center; gap: .4rem;
  font-size: var(--t-xs); font-weight: 600; line-height: 1.2;
  padding-block: .22rem; padding-inline: .5rem .6rem; border-radius: var(--r-chip);
  white-space: nowrap; vertical-align: .08em;
  color: var(--ink-2); background: var(--surface-3);
}
.badge::before { content: ""; width: .45rem; height: .45rem; border-radius: 50%; background: currentColor; flex: none; }
.badge-read, .badge-good { color: var(--good); background: var(--good-soft); }
.badge-write, .badge-attn { color: var(--warn); background: var(--warn-soft); }
.badge-bad { color: var(--bad); background: var(--bad-soft); }
.badge-default { color: var(--accent); background: var(--accent-soft); }
.badge-idle { color: var(--ink-2); background: var(--surface-3); }
.badge-idle::before { background: transparent; box-shadow: inset 0 0 0 1.5px currentColor; }
/* A chip: an icon and a short fact, side by side. */
.chips { display: flex; flex-wrap: wrap; gap: var(--s2); margin: 0; padding: 0; list-style: none; }
.chip {
  display: inline-flex; align-items: center; gap: .35rem;
  padding: .2rem .6rem; border-radius: var(--r-chip);
  background: var(--surface-2); border: 1px solid var(--line);
  color: var(--ink-2); font-size: var(--t-sm); font-weight: 550; white-space: nowrap;
}
.chip .i { width: .95rem; height: .95rem; }
.chip strong { color: var(--ink); }
.dot { display: inline-block; width: .55rem; height: .55rem; border-radius: 50%; background: var(--ink-3); flex: none; }
.dot.tone-good { background: var(--good); box-shadow: 0 0 0 3px var(--good-soft); }
.dot.tone-warn { background: var(--warn); box-shadow: 0 0 0 3px var(--warn-soft); }
.dot.tone-bad { background: var(--bad); box-shadow: 0 0 0 3px var(--bad-soft); }
.delta {
  display: inline-flex; align-items: center; gap: .15rem; padding: .05rem .45rem;
  border-radius: var(--r-chip); font-size: var(--t-xs); font-weight: 650;
  background: var(--surface-3); color: var(--ink-2);
}
.delta.up { background: var(--good-soft); color: var(--good); }
.delta.down { background: var(--bad-soft); color: var(--bad); }
.delta .i { width: .85rem; height: .85rem; }
/* A tip: an info dot whose words show on hover or focus. */
.tip { position: relative; display: inline-grid; place-items: center; color: var(--ink-3); cursor: help; vertical-align: middle; }
.tip .i { width: .95rem; height: .95rem; }
.tip:hover, .tip:focus { color: var(--accent); outline: none; }
.tip::after {
  content: attr(data-tip); position: absolute; z-index: 30; left: 50%; bottom: calc(100% + 8px);
  transform: translateX(-50%); width: max-content; max-width: 18rem;
  padding: .45rem .65rem; border-radius: 9px; background: var(--ink); color: var(--surface);
  font-size: var(--t-xs); font-weight: 500; line-height: 1.4; text-align: start; white-space: normal;
  box-shadow: var(--shadow-pop); pointer-events: none; display: none;
}
.tip:hover::after, .tip:focus::after { display: block; }

/* ---------------------------------------------------------------- forms */
form { margin: 0; }
label { display: block; margin-top: var(--s4); font-weight: 550; }
.hint { display: block; font-weight: 400; color: var(--ink-3); font-size: var(--t-sm); }
input, select, textarea {
  width: 100%; padding: .6rem .75rem; margin-top: var(--s1);
  font: inherit; font-size: var(--t-base); font-weight: 400;
  color: var(--ink); background: var(--surface);
  border: 1px solid var(--field-line); border-radius: var(--r-ctl);
  transition: border-color .12s, box-shadow .12s;
}
input:hover, select:hover, textarea:hover { border-color: var(--ink-2); }
/* A select has the chevron of the other menus, not the system's arrows. */
select:not([multiple]) {
  -webkit-appearance: none; appearance: none; padding-inline-end: 2.4rem; cursor: pointer;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23646b75' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E");
  background-repeat: no-repeat; background-size: 1.05rem; background-position: right .8rem center;
}
[dir="rtl"] select:not([multiple]) { background-position: left .8rem center; }
input:not([type="checkbox"]):not([type="radio"]):not([type="range"]), select { min-height: 2.75rem; }
textarea { line-height: 1.5; resize: vertical; }
input:focus, select:focus, textarea:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft-2); }
::placeholder { color: var(--ink-3); opacity: 1; }
/* A field: its label, the box, then a hint in small type. */
.field {
  display: flex; flex-direction: column; margin-top: var(--s4);
  font-size: var(--t-sm); font-weight: 550; color: var(--ink-2);
}
.field > label { margin: 0 0 2px; font-weight: 550; color: var(--ink-2); font-size: var(--t-sm); }
.field .hint { order: 3; font-size: var(--t-xs); margin: var(--s1) 0 0; line-height: 1.4; }
.field input, .field select, .field textarea { order: 2; margin: 0; font-size: var(--t-base); }
.field input:disabled { color: var(--ink-2); background: var(--surface-2); }
.field select { cursor: pointer; }

/* Every checkbox is a switch: on, off, nothing in between. */
.check {
  display: flex; gap: var(--s3); align-items: flex-start;
  margin-top: var(--s3); font-weight: 500; cursor: pointer;
}
.check input[type="checkbox"] {
  -webkit-appearance: none; appearance: none; flex: none; position: relative;
  width: 2.35rem; height: 1.35rem; margin: .05rem 0 0; padding: 0;
  border-radius: 999px; border: 0; background: var(--line-2); cursor: pointer;
  transition: background .15s;
}
.check input[type="checkbox"]::after {
  content: ""; position: absolute; top: .15rem; inset-inline-start: .15rem; width: 1.05rem; height: 1.05rem;
  border-radius: 50%; background: #fff; box-shadow: 0 1px 2px #0003; transition: transform .15s;
}
.check input[type="checkbox"]:checked { background: var(--accent); }
.check input[type="checkbox"]:checked::after { transform: translateX(1rem); }
[dir="rtl"] .check input[type="checkbox"]:checked::after { transform: translateX(-1rem); }
.check input[type="checkbox"]:focus-visible { box-shadow: 0 0 0 3px var(--accent-soft-2); outline: none; }
.check input[type="radio"] {
  width: 1.2rem; height: 1.2rem; flex: none; margin: .15rem 0 0; padding: 0;
  accent-color: var(--accent); cursor: pointer; border-radius: 50%;
}
.check .hint { margin-top: 2px; }
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0 var(--s3); }
@media (max-width: 37.49rem) { .grid { grid-template-columns: 1fr; } }
.server { display: grid; grid-template-columns: minmax(0, 1fr) 7rem; gap: 0 var(--s3); }
.server > .field-choice { grid-column: 1 / -1; }
.server-name { padding: 0; margin: 0; font-size: var(--t-sm); font-weight: 600; color: var(--ink); display: flex; align-items: center; gap: var(--s2); }
@media (max-width: 37.49rem) {
  .server { grid-template-columns: minmax(0, 1fr) 6rem; }
}
.scope[data-inactive] > :not(legend):not(.inactive-note) { opacity: .45; }
.inactive-note { font-size: var(--t-sm); font-weight: 550; color: var(--ink-3); margin: var(--s2) 0 0; }
.check:has(input:disabled) { opacity: .5; cursor: not-allowed; }
.check:has(input:disabled) input { cursor: not-allowed; }
.check[data-inactive], .field[data-inactive] { opacity: .5; }
.server-group { border: 0; margin: 0; padding: 0; min-width: 0; background: none; box-shadow: none; }
.server-group + .server-group { margin-top: var(--s5); }
.row { display: flex; gap: var(--s2); align-items: flex-end; flex-wrap: wrap; }
.row > * { flex: 1 1 14rem; }
.row > button, .row > .btn { flex: 0 0 auto; margin-top: var(--s3); }
fieldset {
  border: 1px solid var(--line); border-radius: var(--r-card); background: var(--surface);
  padding: var(--s4) var(--s5) var(--s5); margin: var(--s4) 0; box-shadow: var(--shadow); min-width: 0;
}
legend {
  font-weight: 650; font-size: var(--t-md); padding: 0; margin: 0;
  float: inline-start; width: 100%; display: flex; align-items: center; gap: var(--s3);
}
legend + * { clear: both; }
fieldset > :nth-child(2) { margin-top: var(--s3); }
/* The access choice: three cards, one picked. */
.choices { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(9rem, 100%), 1fr)); gap: var(--s2); margin-top: var(--s3); }
.choices .check {
  margin: 0; padding: var(--s3); border: 1px solid var(--line-2); border-radius: var(--r-ctl);
  background: var(--surface);
}
.choices .check:has(input:checked) { border-color: var(--accent); background: var(--accent-soft); box-shadow: 0 0 0 1px var(--accent); }
details {
  border: 1px solid var(--line); border-radius: var(--r-card); background: var(--surface);
  padding: 0 var(--s5); margin: var(--s4) 0;
}
details[open] { padding-bottom: var(--s5); }
details > summary { cursor: pointer; font-weight: 600; padding: var(--s4) 0; list-style: none; display: flex; align-items: center; gap: var(--s2); }
details > summary::-webkit-details-marker { display: none; }
details > summary::before {
  content: ""; width: .45rem; height: .45rem; border-right: 2px solid currentColor; border-bottom: 2px solid currentColor;
  transform: rotate(-45deg); transition: transform .15s; margin-inline-end: var(--s1);
}
details[open] > summary::before { transform: rotate(45deg); }
[dir="rtl"] details:not([open]) > summary::before { transform: rotate(135deg); }
details > summary:hover { color: var(--accent); }
.sheet > h2:first-child, fieldset > h2:first-child { margin-top: 0; }
.form-foot { display: flex; flex-wrap: wrap; gap: var(--s3) var(--s4); align-items: center; margin-top: var(--s5); }
.form-foot .muted { margin: 0; font-size: var(--t-sm); flex: 1 1 18rem; }

/* -------------------------------------------------------------- notices */
.notice {
  display: flex; gap: var(--s3); align-items: flex-start;
  padding: var(--s3) var(--s4); margin: 0 0 var(--s4);
  border: 1px solid var(--line); border-radius: var(--r-ctl);
  background: var(--surface); color: var(--ink); font-weight: 500;
}
.notice::before {
  content: ""; flex: none; width: .6rem; height: .6rem; margin-top: .45rem; border-radius: 50%;
  background: var(--ink-3);
}
.notice-error { border-color: transparent; background: var(--bad-soft); }
.notice-error::before { background: var(--bad); }
.notice-ok { border-color: transparent; background: var(--good-soft); }
.notice-ok::before { background: var(--good); }
.notice-warn { border-color: transparent; background: var(--warn-soft); }
.notice-warn::before { background: var(--warn); }
.notice-info { background: var(--surface-2); }
.status { margin: var(--s2) 0 0; font-size: var(--t-sm); font-weight: 600; }
.status:empty { display: none; }
.status-error { color: var(--bad); }
.status-ok { color: var(--good); }
.status-busy { color: var(--ink-2); display: flex; align-items: center; gap: var(--s2); }
.status-busy::before {
  content: ""; width: .85rem; height: .85rem; border: 2px solid currentColor; border-right-color: transparent;
  border-radius: 50%; animation: spin .7s linear infinite; flex: none;
}

/* --------------------------------------------------------------- tables */
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
caption { text-align: start; }
th, td {
  text-align: start; padding: .7rem var(--s3);
  border-bottom: 1px solid var(--line); vertical-align: middle;
}
th:first-child, td:first-child { padding-inline-start: 0; }
th:last-child, td:last-child { padding-inline-end: 0; }
thead th {
  font-size: var(--t-xs); color: var(--ink-3); font-weight: 600;
  border-bottom: 1px solid var(--line); padding-top: 0;
}
tbody tr:last-child td, tbody tr:last-child th { border-bottom: 0; }
.num { text-align: end; font-variant-numeric: tabular-nums; }
th.num { text-align: end; }
tr.day th {
  padding: var(--s5) 0 var(--s2); font-size: var(--t-sm); color: var(--ink);
  border-bottom: 1px solid var(--line); background: var(--surface);
}
tbody:first-of-type tr.day th { padding-top: var(--s2); }
.stack tbody td .label { display: none; }
@media (max-width: 37.49rem) {
  .stack thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  .stack tbody tr { display: block; border-bottom: 1px solid var(--line); padding: var(--s3) 0; }
  .stack tbody tr:last-child { border-bottom: 0; }
  .stack tbody tr.day { padding: 0; border-bottom: 0; }
  .stack tbody tr.day th { display: block; }
  .stack tbody td { display: block; border: 0; padding: var(--s1) 0; }
  .stack tbody td.num { text-align: start; }
  .stack tbody td .label {
    display: inline-block; min-width: 5.5rem; color: var(--ink-3);
    font-size: var(--t-xs); font-weight: 600;
  }
  .stack tbody td:first-child .label {
    position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); min-width: 0;
  }
}
.meta {
  display: flex; flex-wrap: wrap; gap: var(--s1) var(--s4); margin: var(--s1) 0 0;
  font-size: var(--t-sm); color: var(--ink-2);
}
.meta div { display: flex; gap: var(--s1); min-width: 0; }
.meta dt { font-weight: 600; }
.meta dd { margin: 0; overflow-wrap: anywhere; }
.meta .mono { font-size: .95em; color: var(--ink); }
.note { margin: var(--s1) 0 0; font-size: var(--t-sm); color: var(--ink-3); }

/* ------------------------------------------------------------ tiles */
/* Tiles sit on a twelve-column grid; each says how wide it is. */
.bento { display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); gap: var(--s4); margin: 0 0 var(--s4); }
.bento > * { grid-column: span 12; min-width: 0; margin: 0; }
.bento > .span-3 { grid-column: span 6; }
@media (min-width: 64rem) {
  .bento > .span-3 { grid-column: span 3; }
  .bento > .span-4 { grid-column: span 4; }
  .bento > .span-5 { grid-column: span 5; }
  .bento > .span-6 { grid-column: span 6; }
  .bento > .span-7 { grid-column: span 7; }
  .bento > .span-8 { grid-column: span 8; }
}
@media (min-width: 37.5rem) and (max-width: 63.99rem) {
  .bento > .span-4, .bento > .span-6 { grid-column: span 6; }
}
@media (min-width: 100rem) {
  .bento > .xl-span-3 { grid-column: span 3; }
  .bento > .xl-span-5 { grid-column: span 5; }
  .bento > .xl-span-4 { grid-column: span 4; }
  .bento > .xl-span-6 { grid-column: span 6; }
  .bento > .xl-span-8 { grid-column: span 8; }
  .bento > .xl-span-9 { grid-column: span 9; }
  .bento > .xl-span-12 { grid-column: span 12; }
}
.tile {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card);
  padding: var(--s5); box-shadow: var(--shadow); min-width: 0;
}
.tile > :last-child { margin-bottom: 0; }
/* A chart fills its tile, so tiles side by side end level. */
.tile { display: flex; flex-direction: column; }
.tile > .chart { flex: 1; display: flex; flex-direction: column; }
.tile > .chart > .plot { flex: 1; grid-template-rows: minmax(170px, 1fr) auto; }
.tile-head { display: flex; align-items: center; gap: var(--s3); margin: 0 0 var(--s4); min-width: 0; }
.tile-head h2, .tile-head h3 { margin: 0; font-size: var(--t-base); font-weight: 600; letter-spacing: -.005em; flex: 1; min-width: 0; }
.tile-head .more-link { margin-inline-start: auto; }
.more-link {
  display: inline-flex; align-items: center; gap: .2rem; font-size: var(--t-sm); font-weight: 600;
  color: var(--ink-2); white-space: nowrap;
}
.more-link:hover { color: var(--accent); text-decoration: none; }
.more-link .i { width: 1rem; height: 1rem; }

/* A figure tile: what it counts, the count, how it moved. */
.stat { display: flex; flex-direction: column; gap: var(--s3); }
.stat-top { display: flex; align-items: center; gap: var(--s3); color: var(--ink-2); font-size: var(--t-sm); font-weight: 550; }
.stat-value {
  font-size: var(--t-3xl); font-weight: 650; line-height: 1; letter-spacing: -.035em;
  font-variant-numeric: tabular-nums; color: var(--ink);
}
.stat-value small { font-size: .45em; font-weight: 600; letter-spacing: 0; color: var(--ink-2); margin-inline-start: .15em; }
.stat-foot { display: flex; align-items: center; flex-wrap: wrap; gap: var(--s2); color: var(--ink-3); font-size: var(--t-sm); min-height: 1.4rem; }
.stat-foot .c-spark { margin-inline-start: auto; }
.stat.alert .stat-value { color: var(--bad); }
@media (max-width: 37.49rem) { .stat-value { font-size: 2rem; } }

/* A level: a share of a whole, its figure over a short bar. A length reads
   more exactly than the arc of a ring or a gauge (NN/G). */
.level { display: inline-flex; flex-direction: column; gap: .4rem; flex: none; width: 7rem; }
.level > strong {
  font-size: var(--t-2xl); font-weight: 650; line-height: 1; letter-spacing: -.02em;
  color: var(--ink); font-variant-numeric: tabular-nums;
}
.level-label { font-size: var(--t-xs); color: var(--ink-3); font-weight: 550; }
.level-track { display: block; height: 6px; border-radius: 999px; background: var(--surface-3); overflow: hidden; }
.level-fill { display: block; height: 100%; border-radius: 999px; background: var(--chart-1); }
.level.tone-good .level-fill { background: var(--good); }
.level.tone-warn .level-fill { background: var(--warn); }
.level.tone-bad .level-fill { background: var(--bad); }
.level.tone-idle > strong { color: var(--ink-3); font-weight: 550; }
.level.md { width: 5.5rem; }
.level.md > strong { font-size: var(--t-xl); }
.level.sm { width: 3.5rem; gap: .3rem; }
.level.sm > strong { font-size: var(--t-sm); letter-spacing: 0; }

/* A meter: parts of a whole, side by side in one bar, with their key. */
.meter { display: flex; height: .6rem; border-radius: 999px; overflow: hidden; background: var(--surface-3); gap: 2px; }
.meter > span { display: block; height: 100%; min-width: 3px; background: var(--chart-1); }
.meter > span:last-child { border-start-end-radius: 999px; border-end-end-radius: 999px; }
.meter > span:first-child { border-start-start-radius: 999px; border-end-start-radius: 999px; }
.meter > span:only-child { border-radius: 999px; }
.meter .m-good { background: var(--good); }
.meter .m-warn { background: var(--warn); }
.meter .m-bad { background: var(--bad); }
.meter .m-idle { background: var(--line-2); }
.meter .m-accent { background: var(--chart-1); }
.meter.thin { height: .4rem; }
.meter-key { display: flex; flex-wrap: wrap; gap: var(--s1) var(--s4); margin: var(--s2) 0 0; padding: 0; list-style: none; font-size: var(--t-sm); color: var(--ink-2); }
.meter-key li { display: inline-flex; align-items: center; gap: .4rem; }
.meter-key strong { color: var(--ink); font-weight: 600; }
.meter-key .sw { width: .6rem; height: .6rem; border-radius: 3px; background: var(--chart-1); flex: none; }
.meter-key .sw.m-good { background: var(--good); } .meter-key .sw.m-warn { background: var(--warn); }
.meter-key .sw.m-bad { background: var(--bad); } .meter-key .sw.m-idle { background: var(--line-2); }

/* A list of rows with an icon or a face in front: calls, accounts, people. */
.rows { list-style: none; margin: 0; padding: 0; }
.rows > li { display: flex; align-items: center; gap: var(--s3); padding: .65rem 0; border-bottom: 1px solid var(--line); min-width: 0; }
.rows > li:first-child { padding-top: 0; }
.rows > li:last-child { border-bottom: 0; padding-bottom: 0; }
.row-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.row-title { font-weight: 600; color: var(--ink); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row-title code { background: none; border: 0; padding: 0; font-size: .92em; }
.row-sub { font-size: var(--t-sm); color: var(--ink-3); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row-sub.wrap { white-space: normal; }
.row-end { display: flex; align-items: center; gap: var(--s3); flex: none; color: var(--ink-3); font-size: var(--t-sm); }
.rows a.row-title:hover { color: var(--accent); }

/* Tasks: what the gateway does in the background. */
.jobs-board > .tile { margin-bottom: var(--s5); }
/* The tasks, a table a state: what, on what, the detail, when. */
table.jobs td { vertical-align: top; }
.job-what { width: 30%; }
.job-on { width: 22%; color: var(--ink-2); font-size: var(--t-sm); overflow-wrap: anywhere; }
.job-on .i { width: .9rem; height: .9rem; vertical-align: -2px; }
.job-when { width: 16%; text-align: end; color: var(--ink-2); font-size: var(--t-sm); }
.job-name { display: flex; align-items: flex-start; gap: var(--s3); }
.job-name > .ico { margin-top: -2px; }
.job-name .row-title { white-space: normal; font-weight: 600; }
.job-of { color: var(--ink-3); font-weight: 500; }
.job-detail { display: flex; flex-wrap: wrap; align-items: center; gap: 2px var(--s2); font-size: var(--t-sm); color: var(--ink-2); }
.job-detail .progress { flex: 1 1 10rem; margin: 0; }
.job-now { font-variant-numeric: tabular-nums; }
.job-last + .job-last::before { content: "·"; margin-inline-end: var(--s2); color: var(--ink-3); }
.job-error { color: var(--ink-2); overflow-wrap: anywhere; }
.job-link { display: inline-flex; align-items: center; gap: 2px; font-weight: 600; }
.job-link .i { width: .9rem; height: .9rem; }
/* In its cell, the detail goes a line a fact. */
.job-more .job-detail { flex-direction: column; align-items: flex-start; }
.job-more .job-detail .progress { flex: none; width: 100%; max-width: 16rem; }
.job-more .job-last + .job-last::before { content: none; }
@media (max-width: 37.49rem) {
  .job-what, .job-on, .job-when { width: auto; }
  table.jobs.stack tbody td.job-when { text-align: start; }
  table.jobs .job-detail { display: inline-flex; }
}
}
.empty {
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: var(--s3);
  padding: var(--s6) var(--s4); color: var(--ink-3); text-align: center; font-weight: 500;
}
.empty .ico { width: 3rem; height: 3rem; border-radius: 14px; background: var(--surface-3); color: var(--ink-3); }

/* The dashboard hero: the state in one line, a dot that says the same. */
.hero { display: flex; align-items: center; gap: var(--s4); margin: 0 0 var(--s5); flex-wrap: wrap; }
.hero h1 { font-size: var(--t-2xl); }
.orb {
  position: relative; display: inline-grid; place-items: center; flex: none;
  width: 3.25rem; height: 3.25rem; border-radius: 50%; background: var(--good-soft); color: var(--good);
}
.orb .i { width: 1.6rem; height: 1.6rem; stroke-width: 2.4; }
.orb::after {
  content: ""; position: absolute; inset: -5px; border-radius: 50%; border: 2px solid currentColor;
  opacity: .0; animation: pulse 2.4s ease-out 1;
}
.orb.tone-warn { background: var(--warn-soft); color: var(--warn); }
.orb.tone-accent { background: var(--accent-soft); color: var(--accent); }
.orb.tone-accent::after { display: none; }
.chips.boxes { margin: 0 0 var(--s4); }
a.chip { color: var(--ink); padding-inline-start: .25rem; }
a.chip:hover { border-color: var(--accent); color: var(--accent); text-decoration: none; }
.orb.tone-bad { background: var(--bad-soft); color: var(--bad); }
@keyframes pulse { 0% { opacity: .5; transform: scale(.85); } 100% { opacity: 0; transform: scale(1.35); } }
.hero-sub { color: var(--ink-3); font-weight: 500; margin: 2px 0 0; font-size: var(--t-sm); }
.hero > div { flex: 1 1 16rem; min-width: 0; }
.hero .tabs { margin-inline-start: auto; }
@media (max-width: 37.49rem) {
  .hero { gap: var(--s3); }
  .hero h1 { font-size: var(--t-xl); }
  .orb { width: 2.5rem; height: 2.5rem; }
  .orb .i { width: 1.25rem; height: 1.25rem; }
  .hero > div { flex-basis: 12rem; }
  .hero .tabs { margin-inline-start: 0; }
}

/* --------------------------------------------------------------- charts */
.chart { margin: 0; min-width: 0; }
.chart figcaption {
  display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between;
  gap: 0 var(--s3); margin-bottom: var(--s4);
  font-size: var(--t-base); font-weight: 600; color: var(--ink);
}
.chart figcaption .sub { font-size: var(--t-sm); font-weight: 500; color: var(--ink-3); }
.legend {
  display: flex; flex-wrap: wrap; gap: var(--s4); align-items: center;
  color: var(--ink-2); font-size: var(--t-sm); margin: calc(-1 * var(--s2)) 0 var(--s4);
}
.key { width: 10px; height: 10px; border-radius: 3px; display: inline-block; margin-inline-end: .4rem; vertical-align: -1px; }
.key-ok { background: var(--chart-1); }
.key-alert { background: var(--chart-alert); }

.plot { display: grid; grid-template-columns: auto 1fr; grid-template-rows: 170px auto; column-gap: var(--s3); }
.scale {
  grid-row: 1; display: flex; flex-direction: column; justify-content: space-between;
  color: var(--ink-3); font-size: var(--t-xs); text-align: end;
  font-variant-numeric: tabular-nums; margin: -.5em 0;
}
.cols {
  grid-row: 1; grid-column: 2; display: flex; align-items: flex-end; gap: 3px;
  border-bottom: 1px solid var(--line-2);
  background-image: linear-gradient(90deg, var(--line) 50%, transparent 50%), linear-gradient(90deg, var(--line) 50%, transparent 50%);
  background-size: 8px 1px, 8px 1px; background-position: 0 0, 0 50%; background-repeat: repeat-x;
}
.slot { position: relative; flex: 1; height: 100%; display: flex; align-items: flex-end; justify-content: center; border-radius: 6px 6px 0 0; }
.col { position: relative; display: flex; flex-direction: column; justify-content: flex-end; width: 64%; max-width: 22px; }
.seg { display: block; width: 100%; }
.seg-ok { background: var(--chart-1); }
.seg-alert { background: var(--chart-alert); border-radius: 5px 5px 0 0; }
.seg.capped { border-radius: 5px 5px 0 0; }
.seg.gapped { margin-bottom: 2px; }
.slot:hover .seg { filter: brightness(1.12); }
.slot:hover { background: var(--accent-soft); }
.col-value {
  position: absolute; bottom: 100%; left: 50%; transform: translateX(-50%);
  margin-bottom: var(--s1); color: var(--ink); font-size: var(--t-xs); font-weight: 600;
  font-variant-numeric: tabular-nums; white-space: nowrap;
}
.axis { grid-row: 2; grid-column: 2; display: flex; gap: 3px; margin-top: var(--s2); color: var(--ink-3); font-size: var(--t-xs); }
.axis .tick { flex: 1; text-align: center; font-variant-numeric: tabular-nums; white-space: nowrap; }

.ranks { list-style: none; margin: 0; padding: 0; display: grid; gap: var(--s3); }
.rank { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 6px var(--s3); align-items: baseline; }
.rank-label { color: var(--ink); font-size: var(--t-sm); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rank-value { color: var(--ink); font-size: var(--t-sm); font-weight: 650; font-variant-numeric: tabular-nums; }
.rank-note { color: var(--ink-3); font-weight: 500; margin-inline-start: var(--s2); }
.rank-track { grid-column: 1 / -1; display: block; height: 8px; background: var(--surface-3); border-radius: 999px; overflow: hidden; }
.rank-track .bar { border-radius: 999px; }
.progress {
  display: block; width: 100%; min-width: 6rem; max-width: 14rem; height: 6px;
  margin: 6px 0 4px; background: var(--surface-3); border-radius: 999px; overflow: hidden;
}
.lede { margin: 0 0 var(--s4); color: var(--ink); font-size: var(--t-md); max-width: 70ch; }
.refresh-note { margin: calc(-1 * var(--s3)) 0 var(--s4); }
.bar { display: block; height: 100%; background: var(--chart-1); border-radius: 999px; }
.c-ok { fill: var(--chart-1); }
.c-spark { width: 112px; height: 26px; vertical-align: middle; }
.chart-note { margin: var(--s3) 0 0; font-size: var(--t-sm); color: var(--ink-3); }
.line-plot { grid-template-rows: 180px auto; }
.line-svg {
  grid-row: 1; grid-column: 2; display: block; width: 100%; height: 180px;
  border-bottom: 1px solid var(--line-2); overflow: visible;
}
.c-line {
  fill: none; stroke: var(--chart-1); stroke-width: 2.25; vector-effect: non-scaling-stroke;
  stroke-linejoin: round; stroke-linecap: round;
}
.c-area { fill: var(--chart-1); opacity: .12; }
.hit { fill: transparent; }
.hit:hover { fill: var(--chart-1); opacity: .1; }
.axis-ends { justify-content: space-between; }

.heat { border-collapse: separate; border-spacing: 3px; table-layout: fixed; }
@media (max-width: 26rem) { .heat { border-spacing: 1px; } .heat tbody th { width: 2.2rem; } }
table.heat th, table.heat td { padding: 0; border: 0; vertical-align: middle; }
.heat thead th { font-weight: 400; font-variant-numeric: tabular-nums; }
.heat tbody th { width: 2.6rem; font-size: var(--t-xs); color: var(--ink-3); font-weight: 500; }
.heat thead th:first-child { width: 2.6rem; }
.heat td { height: 20px; border-radius: 5px; background: var(--surface-3); }
/* Amounts on one blue, light to dark (a sequential ramp, never a rainbow). */
.heat .h1, .heat-key .h1, .year .h1 { background: var(--seq-1); }
.heat .h2, .heat-key .h2, .year .h2 { background: var(--seq-2); }
.heat .h3, .heat-key .h3, .year .h3 { background: var(--seq-3); }
.heat .h4, .heat-key .h4, .year .h4 { background: var(--seq-4); }
.heat .h5, .heat-key .h5, .year .h5 { background: var(--seq-5); }
/* A year, a week a column and a day a cell, as on GitHub. The cells are
   square whatever the width; under 40rem the grid scrolls, latest weeks first. */
.year { width: 100%; min-width: 40rem; border-collapse: separate; border-spacing: 3px; table-layout: fixed; }
table.year th, table.year td { padding: 0; border: 0; vertical-align: middle; }
.year thead th {
  font-size: var(--t-xs); font-weight: 400; color: var(--ink-3); text-align: start;
  white-space: nowrap; overflow: hidden; text-overflow: clip;
}
.year thead th:first-child, .year tbody th { width: 2.6rem; }
.year tbody th { font-size: var(--t-xs); color: var(--ink-3); font-weight: 500; text-align: start; white-space: nowrap; }
/* The names of the days stay in view while the weeks scroll. */
.year tbody th, .year thead th:first-child { position: sticky; inset-inline-start: 0; z-index: 1; background: var(--surface); }
.year td span:first-child { display: block; aspect-ratio: 1; border-radius: 3px; }
.year .h0 { background: var(--surface-3); }
.year td:hover span:first-child { outline: 2px solid var(--ink-2); outline-offset: 1px; }
/* The scroller holds the cells' hidden labels too, or they would widen the page. */
.year-chart .table-wrap { position: relative; padding: 3px 0; }
.heat-key { display: inline-flex; align-items: center; gap: 3px; margin-inline-start: auto; }
.heat-key span { display: inline-block; width: 12px; height: 12px; border-radius: 3px; }
.heat-key span:first-child { margin-inline-start: var(--s1); }
.heat-key span:last-child { margin-inline-end: var(--s1); }
.cloud {
  display: flex; flex-wrap: wrap; justify-content: center; align-items: center;
  gap: .15em .5em; list-style: none; margin: 0; padding: var(--s3) 0;
  font-size: 1rem; line-height: 1.1; text-align: center;
}
@media (max-width: 37.49rem) { .cloud { font-size: .875rem; } }
.cloud li { flex: 0 0 auto; max-width: 100%; margin: 0; padding: 0 .3em; overflow-wrap: break-word; cursor: default; }
.cloud .sep { color: var(--ink-3); font-weight: 400; opacity: .6; }
.cloud li:hover { text-decoration: underline; text-underline-offset: .15em; }
.cloud .size1 { font-size: max(.85em, var(--t-xs)); color: var(--ink-2); }
.cloud .size2 { font-size: 1em; color: var(--ink-2); }
.cloud .size3 { font-size: 1.3em; color: var(--ink); }
.cloud .size4 { font-size: 1.65em; color: var(--ink); font-weight: 550; }
.cloud .size5 { font-size: 2.1em; color: var(--ink); font-weight: 650; }
.cloud .size6 { font-size: 2.7em; color: var(--ink); font-weight: 700; letter-spacing: -.02em; }
@media (forced-colors: active) {
  .seg-ok, .bar, .c-ok, .meter > span { background: CanvasText; fill: CanvasText; }
  .c-line { stroke: CanvasText; }
  .level-fill { background: CanvasText; }
  .heat td, .year td span { forced-color-adjust: none; }
  .seg-alert { background: Highlight; }
}

/* ------------------------------------------------------------ dashboard */
/* The home page: what asks for the user, the year of mail, then the agenda
   and what the agents changed side by side from a tablet on. */
.home { display: flex; flex-direction: column; gap: var(--s4); margin: 0 0 var(--s4); }
.home > * { min-width: 0; margin: 0; }
.home > .bento { margin: 0; }
.home-pair { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s4); align-items: start; }
.home-pair > .tile { margin: 0; }
@media (min-width: 52.5rem) {
  .home-pair { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (min-width: 100rem) {
  .home { gap: var(--s5); }
  .home-pair { gap: var(--s5); }
}
.recent-rows > li:nth-child(n+7) { display: none; }
@media (min-width: 100rem) {
  .recent-rows > li:nth-child(n+7) { display: flex; }
}
/* Connectors: the tree of the connectors and what each holds, beside what
   is open. On a small screen one pane at a time: the tree alone on the page
   of the connectors, what is open alone elsewhere, with a link back up. */
.ws { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s5); align-items: start; }
.ws-main { min-width: 0; }
.tree {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card);
  padding: var(--s3); box-shadow: var(--shadow); min-width: 0;
}
.tree-head { display: flex; justify-content: space-between; align-items: center; gap: var(--s2); padding: var(--s1) var(--s2) var(--s3); }
.tree-head h2 { margin: 0; font-size: var(--t-md); }
.tree ul { list-style: none; margin: 0; padding: 0; }
.tree-group + .tree-group { margin-top: var(--s2); padding-top: var(--s2); border-top: 1px solid var(--line); }
.tree-node {
  display: flex; align-items: center; gap: var(--s2); padding: .4rem var(--s2); border-radius: var(--r-ctl);
  color: var(--ink); font-weight: 600; text-decoration: none; min-width: 0;
}
.tree-node:hover { background: var(--surface-2); color: var(--ink); text-decoration: none; }
.tree-label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tree-node .avatar { flex: none; }
.tree-node.child { padding-inline-start: 1.1rem; font-weight: 500; font-size: var(--t-sm); color: var(--ink-2); }
.tree-node.child .ico { width: 1.5rem; height: 1.5rem; flex: none; }
.tree-node.child > .i { display: none; flex: none; color: var(--ink-3); }
.tree-node[aria-current] { background: var(--accent-soft); color: var(--accent); }
.ws-up {
  display: inline-flex; align-items: center; gap: var(--s1); margin: 0 0 var(--s1);
  font-size: var(--t-sm); font-weight: 550; color: var(--ink-3); text-decoration: none;
}
.ws-up:hover { color: var(--accent); text-decoration: none; }
.ws-up .i { width: 1rem; height: 1rem; }
.ws-main > .page-head { margin-bottom: var(--s3); }
.ws-main > .page-head h1 { overflow-wrap: anywhere; min-width: 0; }
.ws-main > .page-chips { margin: 0 0 var(--s4); }
.obj-tabs { display: flex; width: fit-content; margin: 0 0 var(--s5); }
.obj-head { flex-wrap: nowrap; align-items: flex-start; }
.obj-head > .pop { margin-top: .35rem; }
/* The calls of one mailbox: its address and its connector go without saying. */
.obj-calls .call-account, .obj-calls .call-connector { display: none !important; }
@media (min-width: 64.01rem) {
  .obj-calls .call-end { grid-template-columns: 5.5rem 4.5rem .55rem; }
}
.ws-cols { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s5); align-items: start; }
.ws-cols > .tile { margin: 0; }
.ws-side { display: flex; flex-direction: column; gap: var(--s5); min-width: 0; }
.ws-side > .tile { margin: 0; }
.big-spark svg { width: 100%; height: auto; max-height: 7rem; display: block; margin: 0 auto; }
.held-rows > li { position: relative; }
.held-rows .row-title::after { content: ""; position: absolute; inset: 0; }
.held-rows .minis .mini, .held-rows .badge { position: relative; }
.held-rows > li:hover .row-title { color: var(--accent); }
.held-rows .row-end { color: var(--ink-3); }
.send-off form { margin-top: var(--s3); }
.sub-title { font-size: var(--t-md); margin: 0 0 var(--s3); }
@media (min-width: 37.5rem) {
  .ws-main .figures { grid-template-columns: repeat(auto-fit, minmax(min(8.5rem, 100%), 1fr)); }
}
@media (max-width: 63.99rem) {
  .ws > .tree { display: none; }
  .ws-index > .tree { display: block; }
  .ws-index > .ws-main { display: none; }
  .ws-index .tree-head h2 { font-size: var(--t-xl); }
  .tree-node.child { padding-block: .7rem; font-size: var(--t-base); }
  .tree-node.child > .i { display: block; }
  .ws-up { color: var(--accent); font-size: var(--t-base); }
}
@media (max-width: 37.49rem) {
  .ws-main > .obj-head h1 { font-size: var(--t-xl); }
  .obj-tabs { width: 100%; }
  .obj-tabs a { flex: 1 0 auto; justify-content: center; }
}
@media (min-width: 64rem) {
  .ws { grid-template-columns: 16rem minmax(0, 1fr); }
  .ws > .tree { order: -1; }
  .tree { position: sticky; top: var(--s6); max-height: calc(100vh - 2 * var(--s6)); overflow-y: auto; }
  .ws-up > .i, .ws-up-list { display: none; }
}
@media (min-width: 75rem) {
  .ws { grid-template-columns: 18rem minmax(0, 1fr); }
  .ws-cols { grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); }
}
a.stat-link { color: inherit; text-decoration: none; }
a.stat-link:hover { border-color: var(--line-2); }
.stat-link .stat-foot span { color: var(--ink-3); font-weight: 500; }
.agenda-rows .when {
  flex: none; display: flex; flex-direction: column; width: 7.5rem;
  font-size: var(--t-sm); font-weight: 550; color: var(--ink-2); font-variant-numeric: tabular-nums;
}
.agenda-rows .when-day { display: block; }
.agenda-rows .when-day::first-letter, .change-rows .row-end > span::first-letter { text-transform: uppercase; }
.agenda-rows .when-time { color: var(--ink-3); }
.agenda-rows .row-title, .todo-rows .row-title, .change-rows .row-title { white-space: normal; overflow: visible; }
.tile-sub { margin: var(--s5) 0 var(--s1); font-size: var(--t-sm); color: var(--ink-3); }
.row-sub.late { color: var(--bad); font-weight: 550; }
.change-rows .row-end > span { display: inline-block; white-space: nowrap; font-size: var(--t-sm); font-weight: 500; color: var(--ink-3); }
.tile-note { margin: var(--s3) 0 0; font-size: var(--t-sm); color: var(--ink-3); }
/* A phone: the moment of a change under its words, not beside them. */
@media (max-width: 37.49rem) {
  .change-rows > li { flex-wrap: wrap; }
  .rows.change-rows > li > .row-end { order: 3; flex: 1 0 100%; justify-content: flex-start; margin-inline-start: calc(2rem + var(--s3)); margin-top: calc(-1 * var(--s2)); }
  .agenda-rows .when { width: 6rem; }
}
/* Without a calendar or a mailbox, the areas they would take stay empty. */
.home-themes { display: flex; flex-direction: column; }
.home-themes > .chart { flex: 1; display: flex; flex-direction: column; }
.home-themes .cloud { flex: 1; align-content: center; }
.home-themes > .legend { margin: var(--s3) 0 0; }
.figures {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(min(13rem, 100%), 1fr));
  gap: var(--s4); margin: 0 0 var(--s4);
}
/* Six figures: one row on a computer, two rows of three below; never five
   and a lone one under them. */
@media (min-width: 37.5rem) {
  .figures:has(> .figure:nth-child(6):last-child) { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (min-width: 75rem) {
  .figures:has(> .figure:nth-child(6):last-child) { grid-template-columns: repeat(6, minmax(0, 1fr)); }
}
.figure {
  display: flex; flex-direction: column; gap: 2px; margin: 0; padding: var(--s4) var(--s5);
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card); box-shadow: var(--shadow);
}
.figure dt { font-size: var(--t-sm); font-weight: 550; color: var(--ink-2); display: flex; align-items: center; gap: var(--s2); }
.figure dt .ico { margin-inline-end: var(--s1); }
.figure dd { margin: 0; }
.figure .figure-value {
  margin: var(--s2) 0 0;
  font-size: 2rem; font-weight: 650; line-height: 1.05; letter-spacing: -.03em;
  font-variant-numeric: tabular-nums;
}
.figure-note { color: var(--ink-3); font-size: var(--t-sm); font-weight: 500; }
.figure-extra { margin-top: var(--s2) !important; }
.page-chips { margin: calc(-1 * var(--s3)) 0 var(--s5); align-items: center; }
.page-head h1 .avatar { margin-inline-end: var(--s1); }
.figure-alert .figure-value { color: var(--bad); }
.figure-alert dt .ico { background: var(--bad-soft); color: var(--bad); }
@media (max-width: 37.49rem) {
  .figures { grid-template-columns: 1fr 1fr; gap: var(--s3); }
  .figure { padding: var(--s3) var(--s4); }
  .figure .figure-value { font-size: 1.5rem; }
}

.part { margin-top: var(--s7); }
.part:first-child { margin-top: 0; }
/* The sections of a statistics page: the volume and the people across, the
   spam and the files side by side from a laptop on. */
@media (min-width: 64rem) {
  .parts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: var(--s5); align-items: start; }
  .parts > .part { margin-top: var(--s6); }
  .parts > .part:first-child, .parts > .part.full { grid-column: 1 / -1; }
  .parts > .part:first-child { margin-top: 0; }
}
/* On a big screen the senders and recipients take two thirds, the spam the
   third beside them, rather than a ranking stretched across. */
@media (min-width: 100rem) {
  .parts:has(> .part-people + .part) { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .parts > .part.part-people:has(+ .part) { grid-column: span 2; }
  .parts > .part-people + .part, .parts > .part-people + .part.full { grid-column: span 1; }
  .parts > .part-people + .part + .part { grid-column: 1 / -1; }
}
/* Several rankings in one panel, picked with a row of buttons: the
   stylesheet hides the others, each keeping its caption for a screen reader. */
.sw-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--s2) var(--s3); margin: 0 0 var(--s4); }
.sw-head .panel-title { margin: 0; }
.sw-controls { display: flex; flex-wrap: wrap; gap: var(--s2); }
.switcher > .sw-controls { margin: 0 0 var(--s4); }
.sw-view > .chart > figcaption {
  position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden;
  clip: rect(0 0 0 0); white-space: nowrap; border: 0;
}
.switcher:has(.sw-by-domain:checked) .v-by-address,
.switcher:has(.sw-by-address:checked) .v-by-domain,
.switcher:has(.sw-p-all:checked) .v-p-30,
.switcher:has(.sw-p-30:checked) .v-p-all { display: none; }
@supports not selector(:has(*)) {
  .sw-controls { display: none; }
  .sw-view + .sw-view { margin-top: var(--s5); }
  .sw-view > .chart > figcaption { position: static; width: auto; height: auto; margin: 0 0 var(--s4); clip: auto; white-space: normal; }
}
/* Facts at the top of a panel: a line, not a box in a box. */
.panel > .strip { background: none; border: 0; box-shadow: none; padding: 0; margin: 0 0 var(--s5); }
.part-head {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: var(--s2) var(--s4); margin: 0 0 var(--s4);
}
.part-head h2 { margin: 0; font-size: var(--t-lg); display: flex; align-items: center; gap: var(--s3); }
.part > .lead { margin: calc(-1 * var(--s2)) 0 var(--s4); }
.panel-title { margin: 0 0 var(--s4); font-size: var(--t-base); line-height: 1.3; display: flex; align-items: center; gap: var(--s2); }
.panels { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s4); }
@media (min-width: 52.5rem) {
  .panels { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
  .panels > .wide { grid-column: 1 / -1; }
}
.panel {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card);
  padding: var(--s5); min-width: 0; box-shadow: var(--shadow);
}
.panel > :last-child { margin-bottom: 0; }
.panel > .muted:only-child { margin: 0; }
.panel-empty { color: var(--ink-3); margin: 0; font-weight: 500; }

/* Views as a segmented control. */
.tabs {
  display: inline-flex; gap: 2px; padding: 3px; margin: 0 0 var(--s5);
  background: var(--surface-3); border-radius: 12px; overflow-x: auto; scrollbar-width: none; max-width: 100%;
}
.tabs a {
  flex: none; display: inline-flex; align-items: center; gap: var(--s2);
  padding: .4rem .9rem; border-radius: 9px;
  color: var(--ink-2); font-size: var(--t-sm); font-weight: 600; text-decoration: none; white-space: nowrap;
}
.tabs a .i { width: 1rem; height: 1rem; }
.tabs a:hover { color: var(--ink); text-decoration: none; }
.tabs a[aria-current="page"] { color: var(--ink); background: var(--surface); box-shadow: 0 1px 3px #16191d26; }
.hero .tabs { margin-bottom: 0; }
.more { margin: var(--s4) 0 0; font-weight: 600; font-size: var(--t-sm); }

.dash-grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0 var(--s5); align-items: start; }
@media (min-width: 52.5rem) {
  .dash-grid { grid-template-columns: minmax(0, 2fr) minmax(0, 1fr); }
  .dash-grid.even { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
}
.health th[scope="row"] { color: var(--ink); font-weight: 600; }
.health th .block { font-weight: 400; }
.health td { vertical-align: middle; }
.spark-cell { white-space: nowrap; }
.feed { list-style: none; margin: 0; padding: 0; }
.feed li { padding: var(--s3) 0; border-bottom: 1px solid var(--line); }
.feed li:first-child { padding-top: 0; }
.feed li:last-child { border-bottom: 0; padding-bottom: 0; }
.feed .badge { margin-inline-end: var(--s1); }
.feed-main { display: flex; flex-wrap: wrap; gap: var(--s2); align-items: center; }
.feed-sub { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0 var(--s3); font-size: var(--t-sm); color: var(--ink-3); margin-top: var(--s1); }
.feed-more { margin: var(--s4) 0 0; }
.steps { list-style: none; counter-reset: step; padding: 0; margin: var(--s4) 0 var(--s5); display: grid; gap: var(--s3); }
.steps li { counter-increment: step; display: flex; gap: var(--s3); align-items: flex-start; }
.steps li::before {
  content: counter(step); flex: none; display: grid; place-items: center;
  width: 1.75rem; height: 1.75rem; border-radius: 50%; background: var(--accent-soft); color: var(--accent);
  font-weight: 700; font-size: var(--t-sm);
}
@media (max-width: 37.49rem) {
  .health thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  .health tr { display: grid; grid-template-columns: 1fr auto; gap: var(--s1) var(--s3); padding: var(--s3) 0; border-bottom: 1px solid var(--line); }
  .health tr:last-child { border-bottom: 0; }
  .health th, .health td { border: 0; padding: 0; }
  .health td.num { display: none; }
}

/* ----------------------------------------------------------- connectors */
.cards { display: flex; flex-direction: column; gap: var(--s4); }
/* Side by side on a big screen, two or three to a row. */
/* Connectors side by side from 1200 px on: what each one may do sits under
   the address, the buttons at the end of the row, so a half width holds it. */
@media (min-width: 75rem) {
  .cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(34rem, 100%), 1fr)); align-items: start; }
  .cards > * { margin: 0; }
}
.connector { padding: 0; overflow: hidden; }
.connector-head {
  display: flex; flex-wrap: wrap; align-items: center; gap: var(--s3);
  padding: var(--s4) var(--s5); border-bottom: 1px solid var(--line);
}
.connector-head h2 { margin: 0; font-size: var(--t-md); flex: 1 0 auto; }
.vitals { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s2) var(--s3); font-size: var(--t-sm); color: var(--ink-2); }
.vitals .mini { margin: 0; }
.attached-rows { padding: var(--s2) var(--s5); }
.attached-rows > li { padding: var(--s3) 0; }
.attached-rows > li:first-child { padding-top: var(--s3); }
.attached-rows > li:last-child { padding-bottom: var(--s3); }
.attached-rows .row-line form { margin: 0; }
.attached-rows .row-line .quiet { min-height: 0; padding: .1rem .5rem; font-size: var(--t-xs); }
.tools { display: inline-flex; align-items: center; gap: 2px; }
.tools form { margin: 0; }
.icon-btn.danger { color: var(--ink-3); border-color: transparent; background: transparent; box-shadow: none; }
.icon-btn.danger:hover { color: var(--bad); background: var(--bad-soft); border-color: transparent; }
.empty-note { display: flex; align-items: center; gap: var(--s3); padding: var(--s4) var(--s5); color: var(--ink-2); font-weight: 500; }
.connector-foot {
  display: flex; flex-wrap: wrap; justify-content: space-between; gap: var(--s3);
  padding: var(--s3) var(--s5); border-top: 1px solid var(--line); background: var(--surface-2);
}
.connector-foot .actions { gap: var(--s2); margin: 0; }
.connector-foot .manage { gap: 0; }
@media (max-width: 52.49rem) {
  .attached-rows > li { flex-wrap: wrap; }
  .attached-rows .row-main { flex: 1 1 calc(100% - 3rem); }
  .attached-rows .row-end { width: 100%; justify-content: space-between; padding-inline-start: calc(1.85rem + var(--s3)); }
}

.slip { margin: 0 0 var(--s4); display: grid; gap: 0; border: 1px solid var(--line); border-radius: var(--r-ctl); overflow: hidden; }
.slip > div { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: var(--s1) var(--s3); padding: var(--s3) var(--s4); background: var(--surface); }
.slip > div + div { border-top: 1px solid var(--line); }
.slip dt { grid-column: 1 / -1; font-size: var(--t-xs); font-weight: 600; color: var(--ink-3); }
.slip dt label { margin: 0; font-weight: 600; }
.slip dd { margin: 0; display: contents; }
.slip code { background: none; border: 0; padding: 0; font-size: var(--t-base); color: var(--ink); }
pre.script code {
  display: block; background: none; border: 0; padding: 0;
  font-size: var(--t-sm); color: var(--ink); overflow-wrap: anywhere;
}
.field textarea { resize: vertical; min-height: 10rem; line-height: var(--lh); tab-size: 4; }
.field textarea.short { min-height: 0; }
.scan { display: grid; gap: var(--s3); margin-top: var(--s5); }
.scan progress { width: 100%; height: .5rem; accent-color: var(--accent); }
.scan .table-wrap { position: relative; }
.scan-found td.tick { width: 2.5rem; }
/* A row to move or not: a plain tick box, as in a mail client's list. */
.scan-found td.tick input {
  appearance: auto; width: 1.15rem; height: 1.15rem; margin: 0; padding: 0;
  border: 0; background: none; box-shadow: none; accent-color: var(--accent); cursor: pointer;
}
.scan-found td.tick input:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.scan form > .actions { margin-top: var(--s4); }
.rules-list { margin-top: var(--s6); }
.panel > .scan:first-child, .panel > .rules-list:first-child { margin-top: 0; }
.rules-form .actions { margin-top: var(--s3); }
.rules-help { margin: var(--s4) 0; }
.rules-help summary { cursor: pointer; font-weight: 600; }
.rules-help p { margin-top: var(--s3); }

/* ---------------------------------------------------------------- admin */
/* Facts as a list of lines, the word on one side and the value on the
   other, in as many columns as fit: no box around each one. */
.facts {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(min(16rem, 100%), 1fr));
  gap: 0 var(--s6); margin: 0 0 var(--s4);
}
.facts div {
  display: flex; align-items: center; justify-content: space-between; gap: var(--s3);
  padding: .7rem 0; border-bottom: 1px solid var(--line); min-width: 0;
}
.facts dt { font-size: var(--t-sm); font-weight: 500; color: var(--ink-2); display: flex; align-items: center; gap: var(--s2); min-width: 0; }
.facts dd { margin: 0; font-variant-numeric: tabular-nums; font-weight: 600; color: var(--ink); text-align: end; white-space: nowrap; }
.tags { display: inline-flex; flex-wrap: wrap; gap: var(--s1); margin-inline-start: var(--s2); vertical-align: middle; }
.tags:empty { display: none; }
a.strong { font-weight: 600; }
.lead .badge { margin-inline-end: var(--s2); }
.register td { vertical-align: middle; }
.register .actions { justify-content: flex-end; }
@media (max-width: 37.49rem) {
  .register td.num { text-align: start; }
  .register .actions { justify-content: flex-start; }
}
.who-cell { display: flex; align-items: center; gap: var(--s3); min-width: 0; }

/* A tile split in two: a level on one side, its figures on the other. */
.split { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s3) var(--s4); }
.split-side { display: flex; flex-direction: column; gap: var(--s1); min-width: 0; }
.split-side .stat-value { font-size: var(--t-2xl); color: var(--bad); }
.dots { display: inline-flex; gap: .45rem; align-items: center; margin-inline-end: var(--s2); }
.count { font-weight: 650; color: var(--ink); min-width: 2.5ch; text-align: end; }
.mini { display: inline-flex; align-items: center; gap: .2rem; margin-inline-end: .7rem; color: var(--ink-3); font-weight: 550; }
.mini .i { width: .9rem; height: .9rem; }
.conn-rows .c-spark { width: 96px; height: 24px; }
.conn-rows .badge { min-width: 0; }
@media (max-width: 37.49rem) {
  .conn-rows .c-spark, .conn-rows .count { display: none; }
}

/* A ranking with a face or an icon before each name. */
.rank.with-mark { grid-template-columns: auto minmax(0, 1fr) auto; column-gap: var(--s3); }
.rank.with-mark .rank-mark { grid-row: span 2; align-self: center; display: inline-flex; }
.rank.with-mark .rank-track { grid-column: 2 / -1; }
/* Facts in a row: a bar or an icon, a figure, a word. */
.strip {
  display: flex; flex-wrap: wrap; align-items: center; gap: var(--s4) var(--s6);
  padding: var(--s4) var(--s5); margin: 0 0 var(--s4);
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card); box-shadow: var(--shadow);
}
.fact { display: flex; align-items: center; gap: var(--s3); min-width: 0; }
.fact > div > strong { display: block; font-size: var(--t-lg); font-weight: 650; letter-spacing: -.02em; line-height: 1.15; color: var(--ink); }
.fact > div > span { display: block; font-size: var(--t-sm); color: var(--ink-3); font-weight: 500; }
.strip > .tip { margin-inline-start: auto; }
/* Facts under short headings, a column each, with room around them. */
.facts-groups {
  position: relative; display: grid; grid-template-columns: repeat(auto-fit, minmax(min(12rem, 100%), 1fr));
  gap: var(--s5) var(--s6); padding: var(--s5) var(--s6); margin: 0 0 var(--s5);
  background: var(--surface-2); border-radius: 14px;
}
.facts-group { display: flex; flex-direction: column; gap: var(--s4); min-width: 0; }
.facts-title {
  margin: 0; font-size: var(--t-xs); font-weight: 650; letter-spacing: .06em; text-transform: uppercase;
  color: var(--ink-3);
}
.facts-group .fact[title] { cursor: default; }
.facts-groups > .tip { position: absolute; top: var(--s4); inset-inline-end: var(--s4); }
@media (max-width: 37.49rem) {
  .facts-groups { grid-template-columns: 1fr 1fr; gap: var(--s4); padding: var(--s4); }
}
@media (max-width: 37.49rem) { .strip { gap: var(--s3) var(--s4); padding: var(--s3) var(--s4); } .fact { flex: 1 1 9rem; } }

/* ----------------------------------------------------------------- misc */
.filters { display: flex; flex-wrap: wrap; gap: var(--s2); align-items: flex-end; margin: 0 0 var(--s4); }
.filters.period { margin-bottom: var(--s2); }
.filters.period + p { margin-bottom: var(--s5); }
.filters .field { margin: 0; flex: 1 1 9rem; }
.filters .field-narrow { flex: 0 1 6rem; }
.filters .actions { align-self: flex-end; }
.setting { display: flex; flex-wrap: wrap; gap: var(--s3); align-items: flex-end; margin: var(--s4) 0 var(--s2); }
.setting .field { margin: 0; flex: 0 1 14rem; }
.secret {
  display: flex; gap: var(--s2); align-items: center; flex-wrap: wrap;
  background: var(--surface-2); border: 1px solid var(--line); border-radius: var(--r-ctl); padding: var(--s2) var(--s3);
}
.secret code { background: transparent; border: 0; padding: 0; }
.spin {
  width: 1em; height: 1em; border: 2px solid currentColor; border-right-color: transparent;
  border-radius: 50%; display: inline-block; animation: spin .7s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }
/* ------------------------------------------------------------ toasts */
/* A success says so for a few seconds, then goes; hovering keeps it. */
.toast {
  position: fixed; z-index: 60; inset-inline-end: var(--s5); bottom: var(--s5);
  display: flex; align-items: center; gap: var(--s2); max-width: min(26rem, calc(100vw - 2rem));
  padding: .7rem 1rem; border-radius: 14px; background: var(--ink); color: var(--surface);
  font-size: var(--t-sm); font-weight: 550; box-shadow: var(--shadow-pop);
  animation: toast-in .3s ease-out, toast-out .35s ease-in 5s forwards;
}
.toast .i { width: 1.15rem; height: 1.15rem; color: var(--good); flex: none; }
.toast:hover { animation-play-state: paused; }
@keyframes toast-in { from { opacity: 0; transform: translateY(10px); } }
@keyframes toast-out { to { opacity: 0; transform: translateY(10px); visibility: hidden; } }
@media (max-width: 37.49rem) {
  .toast { inset-inline-start: var(--s4); inset-inline-end: var(--s4); width: fit-content; margin: 0 auto; bottom: calc(5rem + env(safe-area-inset-bottom)); }
}
@media (prefers-reduced-motion: reduce) {
  .toast { animation: toast-out 0s linear 6s forwards; }
}
/* ------------------------------------------------------------ forms */
/* A form reads in one column, top to bottom: side-by-side groups send the
   eye two ways and get fields skipped (Baymard, "Avoid Multi-Column Forms"). */
.tiles-form { max-width: 52rem; }
.tiles-form .bento { align-items: start; }
.tiles-form .bento > * { grid-column: 1 / -1; }
.tiles-form .tile .row { margin: 0; }
.tiles-form .tile-head + .field, .tiles-form .tile-head + .row .field, .tiles-form .tile-head + .limits > .field:first-child { margin-top: 0; }
label .tip, legend .tip { margin-inline-start: .35rem; }
.field-name .tip { margin-inline-start: 0; }
.field-name { display: inline-flex; align-items: center; gap: .35rem; }
.field > .field-name { order: 0; }
.check-line[data-inactive], .limits[data-inactive] > :not(.inactive-note) { opacity: .5; }
.check-line + .check-line { margin-top: var(--s3); }
.tile .field + .check-line, .tile .check-line + .field { margin-top: var(--s4); }
.inactive-note { display: flex; align-items: center; gap: var(--s2); margin: 0 0 var(--s3); }
.connector-gate { margin-top: var(--s4); padding: var(--s3) var(--s4); border-radius: var(--r-ctl); background: var(--surface-2); }
.connector-gate .inactive-note { color: var(--ink-2); margin: 0 0 var(--s2); }
.inactive-note .i { width: 1rem; height: 1rem; }
.tile:has(#sieve:not(:checked)) .sieve-server { display: none; }
.tile:has(#protocol_webdav:checked) .smb-only,
.tile:has(#protocol_smb:checked) .webdav-only { display: none; }
.sieve-server { margin-top: var(--s4); }
.tile .server-group legend { float: none; font-size: var(--t-sm); margin-bottom: var(--s1); }
.tile .server-group legend .i { width: 1rem; height: 1rem; color: var(--accent); }
.tile .server-group + .server-group { margin-top: var(--s4); }
/* The blocklists of the Filters page: by category, a card a list, as many
   to a row as fit; a list turned on takes the accent. */
.list-choices { border: 0; padding: 0; margin: 0; background: none; box-shadow: none; }
.list-card > .facts-title { font-size: var(--t-xs); }
.panel + .panels, .panels + .panel { margin-top: var(--s4); }
.list-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(19rem, 100%), 1fr)); gap: var(--s3); }
.list-card {
  display: flex; flex-direction: column; gap: var(--s2); min-width: 0; padding: var(--s4);
  border: 1px solid var(--line); border-radius: 14px; background: var(--surface);
  transition: border-color .12s, background .12s;
}
.list-card:hover { border-color: var(--line-2); }
.list-card:has(input:checked) { border-color: var(--accent); background: var(--accent-soft); }
.list-card .check { margin: 0; align-items: center; }
.list-name { font-weight: 600; color: var(--ink); overflow-wrap: anywhere; }
.list-what {
  margin: 0; color: var(--ink-2); font-size: var(--t-sm); line-height: 1.45;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
}
.list-meta { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s1) 0; margin-top: auto; padding-top: var(--s1); font-size: var(--t-xs); }
.list-meta .mini { margin-inline-end: var(--s3); }
.list-licence { color: var(--ink-3); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.list-licence:hover { color: var(--accent); text-decoration: none; }
.list-error { display: inline-flex; gap: .3rem; align-items: flex-start; color: var(--warn); font-weight: 550; margin-inline-end: var(--s3); }
.list-error .i { width: .9rem; height: .9rem; margin-top: .1rem; }
/* What to do with a message caught, and the domains never caught: side by
   side under the lists. */
.lists-settings {
  display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s5);
  margin-top: var(--s6); padding-top: var(--s5); border-top: 1px solid var(--line);
}
@media (min-width: 52.5rem) { .lists-settings { grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); align-items: start; } }
.list-action { border: 0; padding: 0; margin: 0; background: none; box-shadow: none; }
.list-action legend { float: none; width: auto; margin: 0 0 var(--s2); font-size: var(--t-sm); font-weight: 550; color: var(--ink-2); }
.list-action .choices { margin-top: 0; grid-template-columns: repeat(auto-fit, minmax(min(13rem, 100%), 1fr)); }
.list-action .card-body .ico { margin-bottom: var(--s1); }
.list-action .inactive-note { margin: var(--s3) 0 0; color: var(--warn); }
.lists-settings > .field { margin-top: 0; }
.lists-settings textarea { min-height: 6.5rem; }
.lists-foot { margin-top: var(--s5); padding-top: var(--s4); border-top: 1px solid var(--line); }
.choices .check.card { padding: var(--s4); align-items: flex-start; }
.card-body { display: grid; gap: 2px; }
.card-body .ico { margin-bottom: var(--s2); }
.card-body strong { font-size: var(--t-base); color: var(--ink); }
.card-body small { font-size: var(--t-sm); font-weight: 500; color: var(--ink-3); line-height: 1.4; }
.choices .check.card:has(input:checked) .ico { background: var(--accent); color: var(--accent-ink); }
details.tile.fold { margin: 0; padding: var(--s4) var(--s5); }
details.tile.fold[open] { padding-bottom: var(--s5); }
details.tile.fold > summary { padding: 0; gap: var(--s3); font-size: var(--t-base); }
details.tile.fold > summary::before { display: none; }
details.tile.fold > summary::after {
  content: ""; margin-inline-start: auto; width: .5rem; height: .5rem; border-right: 2px solid var(--ink-3); border-bottom: 2px solid var(--ink-3);
  transform: rotate(45deg); transition: transform .15s;
}
details.tile.fold[open] > summary::after { transform: rotate(-135deg); }
details.tile.fold[open] > summary { margin-bottom: var(--s4); }
.tiles-form .form-foot .actions { align-items: center; }
.tiles-form .note { display: flex; align-items: center; gap: var(--s2); }
.tiles-form .note .i { width: 1rem; height: 1rem; flex: none; }
.fact-line { display: flex; align-items: center; gap: var(--s3); color: var(--ink-2); }
/* ------------------------------------------------------------ activity */
.period-bar { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s2) var(--s3); margin: 0 0 var(--s4); }
.period-bar .dates { display: inline-flex; align-items: center; gap: var(--s2); color: var(--ink-3); }
.period-bar .dates input { width: auto; min-height: 2.25rem; padding: .3rem .6rem; font-size: var(--t-sm); }
.period-bar .dates .i { width: 1rem; height: 1rem; }
.period-bar:has(input[name="period"][value="custom"]:not(:checked)) .dates { display: none; }
.period-bar.auto:has(input[name="period"][value="custom"]:not(:checked)) button[type="submit"] { display: none; }
.period-bar.auto:not(:has(input[value="custom"])) button[type="submit"] { display: none; }
.filter-bar { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s2); margin: 0 0 var(--s4); }
.filter-bar select { width: auto; flex: 1 1 9rem; min-height: 2.25rem; padding-top: .3rem; padding-bottom: .3rem; font-size: var(--t-sm); }
.filter-bar .limit { display: inline-flex; align-items: center; gap: var(--s1); margin: 0; color: var(--ink-3); }
.filter-bar .limit .i { width: 1rem; height: 1rem; }
.filter-bar .limit input { width: 4.5rem; min-height: 2.25rem; padding: .3rem .5rem; font-size: var(--t-sm); }
.calls > li { display: block; }
.calls .row-sub.mono { font-family: var(--mono); font-size: var(--t-xs); }
.calls .row-note { white-space: normal; }
.row-note.tone-warn { color: var(--warn); }
.row-note.tone-ink { color: var(--ink-2); }
.call-end { display: grid; grid-template-columns: 11rem 10rem 5.5rem 4.5rem .55rem; align-items: center; gap: var(--s3); }
.call-end .mini { margin: 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; display: block; }
.call-end .mini .i { vertical-align: -2px; margin-inline-end: .2rem; }
.call-when { min-width: 4.5ch; text-align: end; font-variant-numeric: tabular-nums; font-weight: 550; color: var(--ink-2); }
.calls > li.day-head {
  display: block; padding: var(--s4) 0 var(--s2); border-bottom: 1px solid var(--line);
  font-size: var(--t-xs); font-weight: 650; color: var(--ink-3); text-transform: none;
}
.calls > li.day-head:first-child { padding-top: 0; }
.timing { gap: var(--s4); font-variant-numeric: tabular-nums; color: var(--ink); font-weight: 550; }
.timing span { display: flex; flex-direction: column; align-items: flex-end; line-height: 1.2; }
.timing small { font-size: var(--t-xs); color: var(--ink-3); font-weight: 500; }
@media (max-width: 64rem) {
  .calls summary { flex-wrap: wrap; }
  .calls .row-main { flex: 1 1 calc(100% - 3rem); }
  .call-end { display: flex; flex-wrap: wrap; width: 100%; justify-content: flex-start; padding-inline-start: calc(1.85rem + var(--s3)); gap: var(--s1) var(--s3); }
  .call-end .mini { display: inline-flex; }
  .call-when { margin-inline-start: auto; }
}
details.call { border: 0; margin: 0; padding: 0; background: none; border-radius: 0; }
details.call[open] { padding: 0; }
details.call > summary { display: flex; align-items: flex-start; gap: var(--s3); padding: 0; cursor: pointer; font-weight: inherit; }
details.call > summary::before { display: none; }
details.call > summary:hover .row-title code { color: var(--accent); }
details.call > summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; border-radius: 8px; }
details.call .call-detail { margin: var(--s3) 0 var(--s2) calc(1.85rem + var(--s3)); }
.call-detail h3 { font-size: var(--t-sm); color: var(--ink-2); margin: var(--s4) 0 var(--s2); }
.cd-head { display: flex; align-items: center; gap: var(--s3); margin: 0 0 var(--s4); }
.cd-head > div { display: flex; flex-direction: column; align-items: flex-start; gap: var(--s1); }
.cd-head code { font-size: var(--t-md); font-weight: 650; background: none; border: 0; padding: 0; }
.call-detail .facts { grid-template-columns: 1fr; margin: 0; }
.call-detail .facts dd { white-space: normal; overflow-wrap: anywhere; }
.args { margin: 0; display: grid; gap: var(--s2); }
.args > div { display: grid; grid-template-columns: minmax(6rem, auto) minmax(0, 1fr); gap: var(--s3); align-items: baseline; }
.args dt { font-size: var(--t-sm); font-weight: 600; color: var(--ink-3); }
.args dd { margin: 0; overflow-wrap: anywhere; }
.args code { white-space: pre-wrap; }
.call-text {
  margin: 0; padding: var(--s3); border-radius: var(--r-ctl); background: var(--surface-2);
  font-family: var(--mono); font-size: var(--t-sm); white-space: pre-wrap; overflow-wrap: anywhere;
}
dialog.drawer {
  position: fixed; inset-block: 0; inset-inline: auto 0; margin: 0; height: 100%; max-height: none;
  width: min(30rem, 100vw); max-width: none; padding: 0; border: 0; border-inline-start: 1px solid var(--line);
  background: var(--surface); color: var(--ink); box-shadow: var(--shadow-pop);
  animation: drawer-in .2s ease-out;
}
dialog.drawer::backdrop { background: rgb(15 17 19 / .4); }
.drawer-head { display: flex; align-items: center; justify-content: space-between; padding: var(--s4) var(--s5); border-bottom: 1px solid var(--line); }
.drawer-head h2 { margin: 0; font-size: var(--t-md); }
.drawer-body { padding: var(--s5); overflow-y: auto; }
.drawer-body .call-detail { margin: 0; }
.call-response .call-text { max-height: 60vh; overflow-y: auto; }
.call-note { display: flex; align-items: center; gap: var(--s2); margin: var(--s2) 0 0; font-size: var(--t-sm); color: var(--ink-3); }
.call-note .i { flex: none; }
/* List and detail on a wide screen: the panel stands beside the list, which
   makes room for it, and the call shown is marked in the list. */
@media (min-width: 100rem) {
  dialog.drawer:not(.docked):not(:modal) {
    z-index: 30; inset-block: var(--s6); height: auto; inset-inline-end: var(--s7);
    width: 32rem; border: 1px solid var(--line); border-radius: var(--r-card); box-shadow: var(--shadow);
    display: flex; flex-direction: column;
  }
  dialog.drawer:not(.docked):not(:modal) .drawer-body { flex: 1; }
  .inside:has(dialog.drawer:not(.docked)[open]:not(:modal)) .live-tile { margin-inline-end: calc(32rem + var(--s5)); }
  .calls > li.is-current { background: var(--accent-soft); border-radius: var(--r-ctl); box-shadow: 0 0 0 var(--s2) var(--accent-soft); }
}
@keyframes drawer-in { from { transform: translateX(24px); opacity: 0; } }
@keyframes drawer-in-rtl { from { transform: translateX(-24px); opacity: 0; } }
[dir="rtl"] dialog.drawer { animation-name: drawer-in-rtl; }
@media (prefers-reduced-motion: reduce) { dialog.drawer { animation: none; } }
@media (max-width: 37.49rem) {
  details.call > summary { flex-wrap: wrap; }
  dialog.drawer { inset: auto 0 0 0; width: 100%; height: auto; max-height: 85vh; border-inline-start: 0; border-top: 1px solid var(--line); border-radius: 20px 20px 0 0; }
}
/* ------------------------------------------------------------ admin */
.tile-head { flex-wrap: wrap; }
.tile-head h2 { flex: 1 0 auto; }
.tile > .strip { background: var(--surface-2); border: 0; box-shadow: none; }
@media (max-width: 37.49rem) {
  .strip { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: var(--s4) var(--s3); padding: var(--s4); }
  .strip > .tip { justify-self: start; }
}
.tile-actions { margin-inline-start: auto; display: flex; align-items: center; gap: var(--s2); flex-wrap: wrap; justify-content: flex-end; }
.tile-actions form { margin: 0; }
.tile-head .more-link + .tile-actions { margin-inline-start: var(--s3); }
.tile-actions .tip::after, .strip > .tip::after { inset-inline-start: auto; inset-inline-end: -8px; transform: none; }
.tile-text { margin: 0; color: var(--ink-2); }
.chip.tone-bad { color: var(--bad); background: var(--bad-soft); border-color: transparent; }
.chip.tone-good { color: var(--good); background: var(--good-soft); border-color: transparent; }
.chip.live { color: var(--accent); background: var(--accent-soft); border-color: transparent; }
.chip.live .i { animation: spin 2.4s linear infinite; }
.faces { display: inline-flex; margin-inline-end: var(--s2); }
.faces .avatar { box-shadow: 0 0 0 2px var(--surface); }
.faces .avatar + .avatar { margin-inline-start: -.4rem; }
.faces-more { margin-inline-start: .3rem; font-size: var(--t-xs); font-weight: 600; color: var(--ink-3); }
.row-line { display: flex; align-items: center; gap: var(--s2); min-width: 0; flex-wrap: wrap; }
.row-line .row-title { flex: 0 1 auto; }
.row-line .badge { font-size: var(--t-xs); }
.minis { display: flex; flex-wrap: wrap; align-items: center; row-gap: 2px; white-space: normal; }
.minis .mini { margin-inline-end: .85rem; }
.minis .badge { font-size: var(--t-xs); margin-inline-end: .85rem; }
.mini small { margin-inline-start: .25rem; font-size: var(--t-xs); color: var(--ink-3); }
.mini.tone-bad { color: var(--bad); }
.row-note { font-size: var(--t-sm); color: var(--bad); font-weight: 500; }
.row-age { min-width: 3.5ch; text-align: end; }
.gauges { gap: var(--s3); }
.gauges .gauge { width: 3.6rem; }
.gauges .row-age { width: 3.2rem; }
.index-rows .row-end .badge { min-width: 6.4rem; justify-content: center; }
.gauge { display: flex; flex-direction: column; align-items: center; gap: 3px; font-size: var(--t-xs); font-weight: 550; color: var(--ink-3); }
/* The indexes, a table: a mailbox a line, each reading a column. */
table.index-table td { vertical-align: middle; }
.index-what { min-width: 14rem; }
.index-what .row-title { display: block; font-weight: 600; }
.index-what .row-sub, .index-what .row-note { display: block; white-space: normal; }
.index-gauge { width: 9rem; }
.index-gauge .gauge { align-items: flex-start; }
.index-gauge .gauge > span { display: none; }
.index-gauge .level.sm { width: 4.5rem; }
/* What was done out of the whole, under its bar. */
.gauge-count { font-size: var(--t-xs); font-weight: 500; color: var(--ink-3); font-variant-numeric: tabular-nums; white-space: nowrap; }
.index-state { width: 9rem; text-align: end; white-space: nowrap; color: var(--ink-3); font-size: var(--t-sm); }
.index-state .badge + .row-age { display: block; margin-top: 2px; }
@media (max-width: 37.49rem) {
  .index-gauge, .index-state { width: auto; text-align: start; }
  table.index-table.stack tbody td.index-gauge, table.index-table.stack tbody td.index-state { display: flex; align-items: center; gap: var(--s2); }
  .index-state .badge + .row-age { display: inline; margin: 0; }
}
.index-rows > li { align-items: center; }
.user-rows .row-end .btn { flex: none; }
@media (max-width: 52.49rem) {
  .index-rows > li { flex-wrap: wrap; }
  .index-rows .row-main { flex: 1 1 calc(100% - 3rem); }
  .index-rows .row-end { width: 100%; justify-content: flex-start; flex-wrap: wrap; }
  .index-rows .row-age { display: none; }
  .gauges .gauge { width: 3.3rem; }
  .index-rows .row-end .badge { min-width: 0; margin-inline-start: auto; }
  .user-rows .row-end { display: none; }
}
.stack-form { display: flex; flex-direction: column; gap: var(--s3); }
.stack-form .field { margin: 0; }
.stack-form button { align-self: stretch; justify-content: center; }
.stack-form .note { margin: 0; }
.check-line { display: flex; align-items: center; gap: var(--s2); }
.check-line .check { margin: 0; align-items: center; }
.choice-form { margin: var(--s4) 0 0; }
.choice-label { display: block; margin: 0 0 var(--s2); font-size: var(--t-sm); font-weight: 550; color: var(--ink-2); }
.choice-row { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s2) var(--s3); }
.choice {
  display: flex; flex-wrap: wrap; flex: 0 1 auto; gap: 2px; margin: 0; padding: 3px; min-width: 0;
  border: 0; border-radius: 12px; background: var(--surface-2);
}
.choice { width: max-content; max-width: 100%; }
.choice label { position: relative; display: block; margin: 0; cursor: pointer; }
.choice input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: pointer; }
.choice span {
  display: block; padding: .3rem .6rem; border-radius: 9px;
  font-size: var(--t-sm); font-weight: 550; color: var(--ink-2); white-space: nowrap;
}
.choice label:hover span { color: var(--ink); }
.choice input:checked + span { background: var(--surface); color: var(--ink); box-shadow: var(--shadow); }
.choice input:focus-visible + span { outline: 2px solid var(--accent); outline-offset: 1px; }
/* A few exclusive choices in a form: all in view, as tall as a box to type
   in, rather than a list to open (NN/G, 2026; GOV.UK). */
.field-choice .choice { margin-top: 2px; border: 1px solid var(--field-line); border-radius: var(--r-ctl); }
.field-choice .choice span { padding: .55rem .85rem; border-radius: 7px; font-size: var(--t-base); font-weight: 500; }
@media (max-width: 37.49rem) {
  /* On a phone the choices share the width, a word wrapping inside its own. */
  .field-choice .choice { display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; width: 100%; }
  .field-choice .choice label { display: grid; }
  .field-choice .choice span { display: grid; place-items: center; padding: .5rem .4rem; white-space: normal; text-align: center; line-height: 1.2; }
}
.field-choice .choice input:checked + span { background: var(--accent); color: var(--accent-ink); box-shadow: none; }
.facts dt .i { width: .95rem; height: .95rem; color: var(--accent); flex: none; }

/* ------------------------------------------------------- one thing to do */
.orb.tone-idle { background: var(--surface-3); color: var(--ink-3); }
.orb.tone-idle::after { display: none; }
.focus-card { width: 100%; text-align: start; gap: var(--s3); margin-top: var(--s2); }
.focus-card .field { margin: 0; }
.focus-card button { width: 100%; }
.focus-actions { display: flex; flex-wrap: wrap; justify-content: center; gap: var(--s2); margin-top: var(--s3); }
button.big { min-height: 3rem; padding: .6rem 1.4rem; font-size: var(--t-md); }
.wizard > button.big { margin-top: var(--s3); }
.wizard .status:empty { display: none; }
.wizard .hero-sub .tip { vertical-align: middle; }
.danger-solid { background: var(--bad); border-color: var(--bad); color: #fff; }
.danger-solid:hover { background: var(--bad); border-color: var(--bad); color: #fff; filter: brightness(.92); }
.me { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s3); }
.me > div { display: flex; flex-direction: column; min-width: 0; flex: 1 1 10rem; }
.me strong { overflow-wrap: anywhere; }
.outside .wizard { margin: var(--s2) auto; }

.bento:empty { display: none; }
.hero-actions { display: flex; flex-wrap: wrap; gap: var(--s2); }
.hero .avatar.lg { width: 3.25rem; height: 3.25rem; font-size: 1.05rem; }
.hero-sub .badge { margin-inline-end: var(--s1); }
.row-end .minis { display: inline-flex; flex-wrap: wrap; gap: var(--s1); justify-content: flex-end; }

/* ------------------------------------------------------- the live log */
.is-hidden { display: none !important; }
.live-tile .filter-bar { margin-bottom: var(--s3); }
.live-filters .search {
  display: inline-flex; align-items: center; gap: var(--s2); flex: 1 1 14rem; min-width: 10rem; margin: 0;
  padding: 0 var(--s3); border: 1px solid var(--line-2); border-radius: var(--r-ctl); background: var(--surface);
}
.live-filters .search:focus-within { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }
.live-filters .search .i { width: 1rem; height: 1rem; color: var(--ink-3); flex: none; }
.live-filters .search input { border: 0; box-shadow: none; margin: 0; padding: .3rem 0; background: transparent; min-height: 2.15rem; width: 100%; font-size: var(--t-sm); }
.live-filters .search input:focus { outline: none; box-shadow: none; }
.live-filters.auto .apply { display: none; }
.live-chip {
  display: inline-flex; align-items: center; gap: .45rem; min-height: 2rem; padding: .25rem .75rem;
  border-radius: var(--r-chip); border: 1px solid var(--good-soft); background: var(--good-soft); color: var(--good);
  font-size: var(--t-sm); font-weight: 600; box-shadow: none;
}
.live-chip:hover { background: var(--good-soft); color: var(--good); border-color: var(--good); }
.live-dot { width: .55rem; height: .55rem; border-radius: 50%; background: currentColor; animation: live 1.6s ease-in-out infinite; }
@keyframes live { 0%, 100% { opacity: 1; } 50% { opacity: .25; } }
.live-chip[data-state="paused"] { background: var(--surface-3); border-color: var(--line); color: var(--ink-2); }
.live-chip[data-state="paused"] .live-dot { animation: none; border-radius: 2px; }
.live-chip[data-state="offline"] { background: var(--warn-soft); border-color: var(--warn-soft); color: var(--warn); }
.calls > li.fresh { animation: fresh 2.6s ease-out; }
@keyframes fresh { 0% { background: var(--accent-soft-2); } 100% { background: transparent; } }
.live-foot { display: flex; justify-content: center; margin-top: var(--s3); }
.live-foot:empty, .live-foot:has(> [hidden]:only-child) { display: none; }
#live-list[aria-busy="true"] { opacity: .5; transition: opacity .2s; }
@media (prefers-reduced-motion: reduce) {
  .live-dot, .calls > li.fresh { animation: none; }
}

/* ------------------------------------------------------- activity: filters, list, call
   Three panes on a wide screen: the filters, the calls, the call open. */
.act { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s4); align-items: start; }
.act > .tile { margin: 0; }
.act-filters { display: flex; flex-direction: column; gap: var(--s3); padding: var(--s4); }
.act-filters .search { display: flex; flex: none; width: 100%; }
.act-facets, .facet-more, .facet {
  margin: 0; padding: 0; border: 0; border-radius: 0; background: none; box-shadow: none;
}
.act-facets[open], .facet-more[open] { padding: 0; }
.act-facets > summary::before, .facet-more > summary::before { display: none; }
.act-facets > summary {
  display: flex; align-items: center; gap: var(--s2); padding: var(--s1) 0; list-style: none; cursor: pointer;
  font-size: var(--t-sm); font-weight: 600; color: var(--ink-2);
}
.act-facets > summary::-webkit-details-marker { display: none; }
.act-facets > summary::after {
  content: ""; margin-inline-start: auto; width: .5rem; height: .5rem; border-right: 2px solid var(--ink-3);
  border-bottom: 2px solid var(--ink-3); transform: rotate(45deg); transition: transform .15s;
}
.act-facets[open] > summary::after { transform: rotate(-135deg); }
.act-facets > summary .i { width: 1rem; height: 1rem; }
.facet-picked {
  min-width: 1.35rem; padding: 0 .4rem; border-radius: 999px; background: var(--accent); color: var(--accent-ink);
  font-size: var(--t-xs); line-height: 1.35rem; text-align: center;
}
.act-facets > .facet { min-width: 0; margin-top: var(--s3); padding-top: var(--s3); border-top: 1px solid var(--line); }
.act-facets > summary + .facet { margin-top: var(--s2); padding-top: 0; border-top: 0; }
.facet legend { margin: 0 0 var(--s1); font-size: var(--t-sm); font-weight: 600; color: var(--ink-2); }
.facet > :nth-child(2) { margin-top: 0; }
.facet-item {
  display: flex; align-items: center; gap: var(--s2); min-height: 2.25rem; margin: 0 calc(-1 * var(--s2));
  padding: 0 var(--s2); border-radius: var(--r-ctl); cursor: pointer; font-size: var(--t-sm); font-weight: 500;
}
.facet-item:hover { background: var(--surface-2); }
.facet-item input { flex: none; width: 1.05rem; height: 1.05rem; margin: 0; accent-color: var(--accent); }
.facet-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.facet-count { color: var(--ink-3); font-variant-numeric: tabular-nums; }
.facet-item.is-zero { color: var(--ink-3); }
.facet-more > summary {
  display: inline-flex; min-height: 2.25rem; padding: 0; align-items: center; list-style: none; cursor: pointer;
  color: var(--accent); font-size: var(--t-sm); font-weight: 550;
}
.facet-more > summary::-webkit-details-marker { display: none; }
.facet-more[open] > summary { display: none; }
.act-foot { display: flex; flex-wrap: wrap; gap: var(--s2); }
.live-filters.auto .act-foot:not(:has(> a:not(.is-hidden))) { display: none; }
.act-list .tile-head { margin-bottom: var(--s2); }
.act-list .call-connector, .act-list .call-took { display: none !important; }
@media (min-width: 64.01rem) {
  .act-list .call-end { grid-template-columns: minmax(0, 10rem) 3.5rem .55rem; gap: var(--s2); }
}
@media (min-width: 100rem) {
  .act-list .call-end { grid-template-columns: minmax(0, 13rem) 4.5rem .55rem; gap: var(--s3); }
}
@media (min-width: 64rem) {
  .act { grid-template-columns: 14rem minmax(0, 1fr); gap: var(--s5); }
  .act-filters { position: sticky; top: var(--s6); max-height: calc(100vh - 2 * var(--s6)); overflow-y: auto; }
  .act-facets > summary { display: none; }
}
/* The call open stands in the third column, beside the list, which stays in use. */
@media (min-width: 75rem) {
  .act:has(> dialog.docked[open]:not(:modal)) { grid-template-columns: 14rem minmax(0, 1fr) 22rem; }
  .act > dialog.docked:not(:modal) {
    position: sticky; top: var(--s6); inset: auto; z-index: auto; grid-column: 3; grid-row: 1;
    display: flex; flex-direction: column; width: auto; height: auto; max-height: calc(100vh - 2 * var(--s6));
    margin: 0; border: 1px solid var(--line); border-radius: var(--r-card); box-shadow: var(--shadow); animation: none;
  }
  .act > dialog.docked:not(:modal) .drawer-body { flex: 1; }
  .act .calls > li.is-current { background: var(--accent-soft); border-radius: var(--r-ctl); box-shadow: 0 0 0 var(--s2) var(--accent-soft); }
}
@media (min-width: 100rem) {
  .act:has(> dialog.docked[open]:not(:modal)) { grid-template-columns: 17rem minmax(0, 1fr) 32rem; }
  .act { grid-template-columns: 17rem minmax(0, 1fr); }
}

/* ------------------------------------------------------- servers that do not answer */
.tile.outage { border-color: var(--bad); box-shadow: 0 0 0 3px var(--bad-soft), var(--shadow); }
.outage .row-note { color: var(--ink-2); font-size: var(--t-sm); }
.outage .row-end { gap: var(--s2); }
.split-label { font-size: var(--t-sm); font-weight: 550; color: var(--ink-3); }
.split-side .dots { flex-wrap: wrap; max-width: 9rem; }

/* ------------------------------------------------------- the new connector */
.stepper { position: relative; max-width: 30rem; margin: 0 auto var(--s6); }
.stepper ol { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(3, 1fr); position: relative; }
.stepper .step { display: flex; flex-direction: column; align-items: center; gap: var(--s2); font-size: var(--t-sm); font-weight: 550; color: var(--ink-3); }
.stepper .step-dot {
  position: relative; z-index: 1; display: grid; place-items: center; width: 2.5rem; height: 2.5rem;
  border-radius: 50%; background: var(--surface); border: 2px solid var(--line-2); color: var(--ink-3);
}
.stepper .step-dot .i { width: 1.1rem; height: 1.1rem; }
.stepper .done .step-dot { background: var(--accent); border-color: var(--accent); color: var(--accent-ink); }
.stepper .done { color: var(--ink-2); }
.stepper .now { color: var(--ink); }
.stepper .now .step-dot { border-color: var(--accent); color: var(--accent); box-shadow: 0 0 0 5px var(--accent-soft); }
.stepper-track { position: absolute; top: 1.2rem; inset-inline-start: 16.667%; inset-inline-end: 16.667%; height: 3px; border-radius: 3px; background: var(--line); }
.stepper-fill { display: block; width: 0; height: 100%; border-radius: 3px; background: var(--accent); transition: width .5s ease; }
.stepper.at-2 .stepper-fill { width: 50%; }
.stepper.at-3 .stepper-fill { width: 100%; }
.stepper + .page-head { justify-content: center; }
.wizard { display: flex; flex-direction: column; align-items: center; text-align: center; gap: var(--s3); max-width: 34rem; margin: var(--s5) auto var(--s5); }
.stepper + .wizard { margin-top: 0; }
.wizard .orb { width: 4rem; height: 4rem; margin-bottom: var(--s2); }
.wizard .orb .i { width: 1.9rem; height: 1.9rem; }
.wizard .orb .mark { width: 2.4rem; height: 1.4rem; }
.wizard h1 { font-size: var(--t-2xl); }
.wizard .notice { width: 100%; text-align: start; }
.wizard-tight { margin-bottom: var(--s4); }
.name-form { display: flex; gap: var(--s2); width: 100%; margin: var(--s3) 0 var(--s1); }
.name-form input { flex: 1; height: 3rem; margin: 0; font-size: var(--t-md); }
.name-form button { height: 3rem; min-height: 3rem; margin: 0; }
.btn.big { min-height: 3rem; padding: .6rem 1.4rem; font-size: var(--t-md); margin-top: var(--s3); }
.intro-steps { list-style: none; margin: var(--s4) 0 var(--s2); padding: 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--s3); width: min(46rem, 100%); }
.intro-steps li { display: flex; flex-direction: column; align-items: center; gap: var(--s1); padding: var(--s4) var(--s3); border-radius: var(--r-card); background: var(--surface); box-shadow: var(--shadow); border: 1px solid var(--line); }
.intro-steps .orb { width: 2.75rem; height: 2.75rem; margin-bottom: var(--s2); }
.intro-steps .orb .i { width: 1.3rem; height: 1.3rem; }
.intro-steps span:last-child { color: var(--ink-3); font-size: var(--t-sm); }
.wizard:has(.intro-steps) { max-width: 46rem; }
.add-tile {
  display: flex; align-items: center; justify-content: center; gap: var(--s3); min-height: 6rem;
  border: 2px dashed var(--line-2); background: transparent; box-shadow: none; color: var(--ink-2); font-weight: 600;
}
.add-tile:hover { border-color: var(--accent); color: var(--accent); text-decoration: none; background: var(--accent-soft); }
.add-tile .ico { background: var(--accent-soft); color: var(--accent); }
.path { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: var(--s1); margin: 0; color: var(--ink-3); }
.path .i { width: .9rem; height: .9rem; }
.page-head + .path { justify-content: flex-start; margin: calc(-1 * var(--s2)) 0 var(--s4); }
.copy-tile { max-width: 46rem; margin: 0 auto; }
.wizard ~ .form-foot { justify-content: center; }
.wizard ~ .form-foot .actions { justify-content: center; }
.copy-row .row-main { gap: 2px; }
.copy-label { display: inline-flex; align-items: center; gap: var(--s1); font-size: var(--t-xs); font-weight: 600; color: var(--ink-3); }
.copy-row code { background: none; border: 0; padding: 0; font-size: var(--t-base); color: var(--ink); overflow-wrap: anywhere; }
.copy-btn .i + .i { display: none; }
.copy-btn.copied { color: var(--good); }
.copy-btn.copied .i:first-of-type { display: none; }
.copy-btn.copied .i + .i { display: block; }
.danger-text { color: var(--bad); }
.danger-text:hover { color: var(--bad); border-color: var(--bad); }
@media (max-width: 37.49rem) {
  .intro-steps { grid-template-columns: 1fr; }
  .intro-steps li { flex-direction: row; text-align: start; gap: var(--s3); }
  .intro-steps .orb { margin: 0; }
  .name-form { flex-direction: column; }
}
/* ------------------------------------------------------ small menus */
.pop { position: relative; display: inline-block; border: 0; border-radius: 0; background: none; padding: 0; margin: 0; }
.pop[open] { padding-bottom: 0; }
.pop > summary { list-style: none; font-weight: 600; }
.pop > summary.btn { padding: .3rem .75rem; display: inline-flex; }
.pop > summary.icon-btn { padding: 0; display: inline-grid; }
.pop > summary::before, .pop > summary::-webkit-details-marker { display: none; }
.pop > summary .i + .i { width: .85rem; height: .85rem; opacity: .6; margin-inline-start: -.1rem; }
.pop[open] > summary.btn { background: var(--surface-2); border-color: var(--ink-3); }
.pop[open] > summary.icon-btn { background: var(--surface-2); color: var(--ink); border-color: var(--line); }
.pop > .menu { inset-inline-start: 0; inset-inline-end: auto; top: calc(100% + 6px); bottom: auto; width: max-content; min-width: 13rem; }
.pop.end > .menu { inset-inline-start: auto; inset-inline-end: 0; }
.menu button.menu-item { min-height: 2.4rem; justify-content: flex-start; }
.menu .menu-item.plain { color: var(--ink); }
.menu .menu-item.plain:hover { background: var(--surface-2); color: var(--ink); }
.menu form + form { border-top: 1px solid var(--line); margin-top: 2px; padding-top: 2px; }
.connector { overflow: visible; }
.connector-foot { align-items: center; border-radius: 0 0 var(--r-card) var(--r-card); }
.attached-rows .row-end { flex-wrap: wrap; row-gap: var(--s2); }
.attached-rows .row-end .tools { margin-inline-start: auto; }
.connector-foot .manage { gap: var(--s1); margin-inline-start: auto; }

/* A connector with nothing attached: the three things to attach. */
.picks { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(10rem, 100%), 1fr)); gap: var(--s2); padding: 0 var(--s5) var(--s5); }
.pick {
  display: flex; align-items: center; gap: var(--s3); padding: var(--s3) var(--s4);
  border: 1px dashed var(--line-2); border-radius: var(--r-ctl); color: var(--ink); font-weight: 550; text-decoration: none;
}
.pick:hover { border-color: var(--accent); border-style: solid; background: var(--accent-soft); color: var(--ink); text-decoration: none; }
.pick .ico { background: var(--accent-soft); color: var(--accent); }
.empty-note + .picks { margin-top: calc(-1 * var(--s1)); }

/* On a phone a tip opens as a bar above the navigation, never off the screen. */
@media (max-width: 37.49rem) {
  .tip::after, .tile-actions .tip::after, .strip > .tip::after {
    position: fixed; inset-inline-start: var(--s4); inset-inline-end: var(--s4); top: auto;
    bottom: calc(5.5rem + env(safe-area-inset-bottom)); transform: none; width: auto; max-width: none;
    font-size: var(--t-sm); padding: .7rem .9rem; border-radius: 14px;
  }
}
/* Lines of a list keep to the screen: what does not fit goes under. */
@media (max-width: 52.49rem) {
  .rows > li { flex-wrap: wrap; }
  .rows > li > .row-end { flex: 0 1 auto; margin-inline-start: auto; flex-wrap: wrap; justify-content: flex-end; max-width: 100%; }
  .rows .row-end .minis { justify-content: flex-start; }
}

/* A tile as tall as its content, beside a longer one. */
.bento > .tile.fit { align-self: start; }
.bento > .stack, .home > .stack { display: flex; flex-direction: column; gap: var(--s4); }
.bento > .stack > .tile:last-child, .home > .stack > .tile:last-child { flex: 1; }

/* Signed out: the card sits in the middle of the window, not at its top. */
.outside .app { min-height: 100vh; min-height: 100dvh; display: flex; flex-direction: column; }
.outside .shell { margin: auto; padding-bottom: calc(var(--s7) + 2.5rem); }
.wizard > h1 + .hero-sub { font-size: var(--t-base); font-weight: 500; color: var(--ink-2); max-width: 32rem; }

/* -------------------------------------------------------------- forms */
/* Inside a tile the first field starts right under its heading. */
.tiles-form .tile-head + .choices { margin-top: 0; }
.tiles-form .tile-head + .grid > .field { margin-top: 0; }
.tiles-form .tile-head + .limits > .inactive-note[hidden] + .field { margin-top: 0; }
.server-group .server { margin-top: var(--s2); gap: var(--s3); }
.server-group .server .field { margin-top: 0; }
/* The buttons of a long form stay in reach while scrolling, on a computer:
   a bar at the bottom, or from 1200 px a column beside the form with the
   list of its sections. */
.form-side { display: contents; }
.form-index { display: none; }
@media (min-width: 52.5rem) and (max-width: 74.99rem) {
  .tiles-form > .form-foot, .tiles-form > .form-side > .form-foot {
    position: sticky; bottom: var(--s4); z-index: 20; margin-top: var(--s4);
    padding: var(--s3) var(--s4); border: 1px solid var(--line); border-radius: var(--r-card);
    background: color-mix(in srgb, var(--surface) 88%, transparent); box-shadow: var(--shadow-pop);
    backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px);
  }
}
@media (min-width: 52.5rem) {
  .tiles-form:not(.side-form) > .form-foot {
    position: sticky; bottom: var(--s4); z-index: 20; margin-top: var(--s4);
    padding: var(--s3) var(--s4); border: 1px solid var(--line); border-radius: var(--r-card);
    background: color-mix(in srgb, var(--surface) 88%, transparent); box-shadow: var(--shadow-pop);
    backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px);
  }
}
@media (min-width: 75rem) {
  .side-form {
    max-width: none; display: grid; grid-template-columns: minmax(0, 52rem) minmax(14rem, 17rem);
    gap: var(--s5); align-items: start;
  }
  .side-form > .bento { grid-column: 1; min-width: 0; }
  .side-form > .form-side {
    display: flex; flex-direction: column; gap: var(--s4);
    grid-column: 2; grid-row: 1; position: sticky; top: var(--s6);
  }
  .side-form .form-foot {
    margin: 0; padding: var(--s4); background: var(--surface);
    border: 1px solid var(--line); border-radius: var(--r-card); box-shadow: var(--shadow);
  }
  .side-form .form-foot .actions { display: flex; flex-direction: column; align-items: stretch; gap: var(--s2); width: 100%; }
  .side-form .form-foot .actions > .btn, .side-form .form-foot .actions > button { width: 100%; justify-content: center; }
  .side-form .form-foot .actions > .tip { align-self: center; }
  .form-index { display: flex; flex-direction: column; gap: 2px; padding: 0 var(--s2); }
  .form-index a {
    padding: .35rem var(--s3); border-inline-start: 2px solid var(--line);
    color: var(--ink-2); font-size: var(--t-sm); font-weight: 500; text-decoration: none;
  }
  .form-index a:hover { color: var(--ink); border-inline-start-color: var(--ink-3); }
  .side-form .tile-head h2, .side-form .fold { scroll-margin-top: var(--s6); }
}
.copy-row { align-items: center; }
/* A setup form in sections: the list of its sections, one section shown at
   a time (the script), the buttons under it. A row of links on a small
   screen, a column beside the section from 1024 px. */
.section-form, .section-split { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s4); align-items: start; }
.section-split { margin-top: var(--s5); }
/* The admin sections: one tile a row beside the menu. */
.admin-pane > .bento { margin: 0; }
.admin-pane > .bento > * { grid-column: 1 / -1; }
.section-body { min-width: 0; }
.section-body > .bento { margin: 0; }
/* Under the tabs, the sections are chips, not a second set of tabs. */
.section-nav { display: flex; gap: var(--s2); overflow-x: auto; scrollbar-width: none; max-width: 100%; }
.section-nav a {
  flex: none; padding: .4rem .9rem; border: 1px solid var(--line); border-radius: 999px; white-space: nowrap;
  color: var(--ink-2); font-size: var(--t-sm); font-weight: 550; text-decoration: none;
}
.section-nav a:hover { color: var(--ink); text-decoration: none; }
.section-nav a[aria-current] { color: var(--accent); background: var(--accent-soft); border-color: transparent; }
.section-form .form-foot {
  margin-top: var(--s4); padding: var(--s4); background: var(--surface);
  border: 1px solid var(--line); border-radius: var(--r-card); box-shadow: var(--shadow);
}
.section-form .form-foot .actions { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s2); }
.js-one .section-body > .bento > * { grid-column: 1 / -1; }
.js-one .section-body > .bento > :not(.is-shown) { display: none; }
.js-one .section-body > .bento > .fold > summary { pointer-events: none; }
.js-one .section-body > .bento > .fold > summary::after { display: none; }
@media (min-width: 64rem) {
  .section-form, .section-split { grid-template-columns: 13rem minmax(0, 1fr); gap: var(--s5); }
  .section-nav {
    flex-direction: column; gap: 2px; position: sticky; top: var(--s6); overflow: visible;
  }
  .section-nav a {
    padding: .55rem var(--s3); border: 0; border-radius: var(--r-ctl); white-space: normal; font-size: var(--t-base);
  }
  .section-nav a:hover { background: var(--surface-2); }
}

/* Rules as a form: one card per rule, conditions and actions as rows of
   boxes, the number of the rule in the margin of its card. */
.rule-sheet { margin-top: var(--s2); }
.rule-list { list-style: none; margin: 0; padding: 0; counter-reset: rule; display: grid; gap: var(--s3); }
.rule-card {
  counter-increment: rule; position: relative; margin: 0;
  padding: var(--s4) var(--s4) var(--s4) calc(var(--s4) + 2rem);
  border: 1px solid var(--line); border-radius: var(--r-card); background: var(--surface);
}
.rule-card::before {
  content: counter(rule); position: absolute; top: var(--s4); inset-inline-start: var(--s4);
  width: 1.5rem; height: 1.5rem; display: grid; place-items: center; border-radius: 50%;
  background: var(--accent-soft); color: var(--accent); font-size: var(--t-xs); font-weight: 650;
  font-variant-numeric: tabular-nums;
}
[dir="rtl"] .rule-card { padding: var(--s4) calc(var(--s4) + 2rem) var(--s4) var(--s4); }
.rule-top { display: flex; gap: var(--s2); align-items: center; }
.rule-top .rule-name { margin: 0; flex: 1 1 auto; font-weight: 550; }
.rule-title { margin: 0; flex: 1 1 auto; font-weight: 600; color: var(--ink); }
.rule-tools { display: flex; gap: 2px; flex: none; }
.rule-part { display: flex; flex-wrap: wrap; gap: var(--s2) var(--s3); align-items: center; margin-top: var(--s4); }
.rule-word { font-size: var(--t-sm); font-weight: 650; color: var(--ink-2); min-width: 4rem; }
.rule-part .rule-match { width: auto; margin: 0; }
.rule-rows { list-style: none; margin: var(--s2) 0 0; padding: 0; display: grid; gap: var(--s2); }
.rule-rows > li { display: flex; flex-wrap: wrap; gap: var(--s2); align-items: center; margin: 0; }
.rule-rows select, .rule-rows input { width: auto; margin: 0; flex: 0 1 auto; min-width: 0; }
.rule-rows .act-value { flex: 1 1 12rem; }
.rule-rows .cond-header { flex: 0 1 11rem; }
.rule-rows [hidden] { display: none; }
.rule-rows > li > .icon-btn { margin-inline-start: auto; }
.rules-form + .muted, .rules-form ~ .muted { margin-top: var(--s4); }
.rule-add { display: inline-flex; gap: var(--s1); align-items: center; margin-top: var(--s2); font-size: var(--t-sm); }
.rule-add .i { width: 1rem; height: 1rem; }
.rule-card .check { margin-top: var(--s4); font-size: var(--t-sm); }
.rule-raw textarea { margin-top: var(--s2); min-height: 0; }
.rule-sheet [hidden] { display: none !important; }
/* The comment above a rule, under its name. */
.rule-comment { margin: var(--s2) 0 0; min-height: 0; font-size: var(--t-sm); color: var(--ink-2); }
/* Branches of a rule: else if and otherwise, each under a dashed line. */
.rule-branch + .rule-branch { margin-top: var(--s4); padding-top: var(--s1); border-top: 1px dashed var(--line); }
.rule-part > .icon-btn { margin-inline-start: auto; }
.rule-more { display: flex; flex-wrap: wrap; gap: var(--s1) var(--s4); margin-top: var(--s3); }
.rule-more .rule-add { margin-top: 0; }
.rule-card:has(> .rule-branches > [data-kind="else"]) [data-add="else"] { display: none; }
/* Values of a condition: one is enough. Several go one to a line, "or"
   in the margin before each but the first. */
.rule-rows .cond-values { display: flex; flex-wrap: wrap; gap: var(--s1) var(--s2); align-items: center; flex: 1 1 14rem; min-width: 0; }
.rule-rows .cond-v { display: flex; gap: 2px; align-items: center; flex: 1 1 10rem; min-width: 0; }
.rule-rows .cond-v .cond-value { flex: 1 1 auto; min-width: 0; }
.rule-rows .cond-v:only-of-type > .icon-btn { display: none; }
.rule-rows > li:has(.cond-v + .cond-v) { align-items: flex-start; }
.rule-rows .cond-values:has(> .cond-v + .cond-v) > .cond-v { flex-basis: 100%; }
.rule-rows .cond-values:has(> .cond-v + .cond-v) > .cond-v::before { content: ""; flex: 0 0 1.75rem; font-size: var(--t-xs); color: var(--ink-2); }
.rule-rows .cond-values:has(> .cond-v + .cond-v) > .cond-v + .cond-v::before { content: attr(data-or); }
.rule-rows .cond-values:has(> .cond-v + .cond-v) > [data-add="value"] { margin-inline-start: 1.75rem; }
/* Sieve the form does not know, as written, in its place. */
.rule-rows .cond-sieve, .rule-rows .act-sieve { flex: 1 1 18rem; margin: 0; min-height: 0; font-size: var(--t-sm); field-sizing: content; }
.rule-comment { field-sizing: content; }
.rule-raw .hint { margin: var(--s2) 0 0; font-size: var(--t-xs); }
.rule-empty { margin: 0 0 var(--s3); }
.rule-list:has(> li) + .rule-empty { display: none; }
.rule-sheet > [data-add="rule"] { margin-top: var(--s3); display: inline-flex; gap: var(--s1); align-items: center; }
.rule-note { font-size: var(--t-xs); margin: var(--s3) 0 0; }
/* Without scripting the buttons that add and move parts do nothing. */
.rule-sheet:not(.live) button[type="button"] { display: none; }
.sheet-tools { display: flex; gap: var(--s2); align-items: center; }
@media (max-width: 37.49rem) {
  .rule-card { padding: var(--s3); }
  [dir="rtl"] .rule-card { padding: var(--s3); }
  .rule-card::before { position: static; margin-bottom: var(--s2); }
  /* A box to a line; the button that removes the row follows the last one. */
  .rule-rows > li > select, .rule-rows > li > input, .rule-rows > li > .cond-values,
  .rule-rows > li > textarea { flex: 1 1 calc(100% - 2.75rem); }
}

@media (prefers-reduced-motion: reduce) {
  .stepper-fill { transition: none; }
  .spin, .status-busy::before, .orb::after, .chip.live .i { animation: none; }
  button:active, .btn:active { transform: none; }
  .check input[type="checkbox"], .check input[type="checkbox"]::after, .tip::after { transition: none; }
}
"""

APP_JS = """
'use strict';

// --- helpers ---------------------------------------------------------------
function $(id) { return document.getElementById(id); }

// The texts of this script in the language of the page (the page writes them
// in the data-i18n attribute of the document; none in English), and the
// language the dates follow.
const I18N = (function () {
  try { return JSON.parse(document.documentElement.dataset.i18n || '{}'); } catch (e) { return {}; }
})();
// Arabic keeps Latin digits, as the pages write them (the CLDR's default).
const PAGE_LANG = document.documentElement.lang === 'ar'
  ? 'ar-u-nu-latn' : (document.documentElement.lang || undefined);
function T(text, values) {
  let out = I18N[text] || text;
  for (const key in values || {}) out = out.split('{' + key + '}').join(values[key]);
  return out;
}

function setStatus(id, message, kind) {
  const node = $(id);
  if (!node) return;
  node.textContent = message || '';
  node.className = 'status' + (kind ? ' status-' + kind : '');
}

function busy(button, label) {
  if (!button) return function () {};
  const original = button.innerHTML;
  button.disabled = true;
  button.innerHTML = '<span class="spin" aria-hidden="true"></span>' + label;
  return function restore() { button.disabled = false; button.innerHTML = original; };
}

async function postJSON(url, body) {
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  const payload = await response.json().catch(function () { return {}; });
  if (!response.ok) throw new Error(payload.error || ('HTTP ' + response.status));
  return payload;
}

function b64urlToBuf(value) {
  value = value.replace(/-/g, '+').replace(/_/g, '/');
  const pad = value.length % 4;
  if (pad) value += '='.repeat(4 - pad);
  const binary = atob(value);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) out[i] = binary.charCodeAt(i);
  return out.buffer;
}

function bufToB64url(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\\+/g, '-').replace(/\\//g, '_').replace(/=+$/, '');
}

// A group of radio buttons stands for one field: its value is the checked one.
function fieldValue(node) {
  if (node.type === 'checkbox') return node.checked;
  if (node.getAttribute('role') === 'radiogroup') {
    const on = node.querySelector('input:checked');
    return on ? on.value : '';
  }
  return node.value.trim();
}
function setField(node, value) {
  if (node.getAttribute('role') === 'radiogroup') {
    for (const radio of node.querySelectorAll('input')) radio.checked = radio.value === String(value);
    return;
  }
  node.value = value;
}
function fields(names) {
  const out = {};
  for (const name of names) {
    const node = $(name);
    if (!node) continue;
    out[name] = fieldValue(node);
  }
  return out;
}

// --- passkeys --------------------------------------------------------------
function passkeySupport() {
  if (!window.isSecureContext) {
    return T('Passkeys need a secure page. Open this over https, or on http://localhost while you are setting it up.');
  }
  if (!window.PublicKeyCredential || !navigator.credentials) {
    return T('This browser has no passkey support. Try Safari, Chrome, Edge or Firefox.');
  }
  return '';
}

function passkeyError(error) {
  const name = error && error.name;
  if (name === 'NotAllowedError') return T('That was cancelled, or it timed out. Try again.');
  if (name === 'InvalidStateError') return T('This device already has a passkey for this account. Sign in instead.');
  if (name === 'SecurityError') return T('The page address does not match the passkey. Open the gateway on its usual https address.');
  return (error && error.message) || T('Something went wrong.');
}

async function doRegister(button) {
  const unsupported = passkeySupport();
  if (unsupported) { setStatus('err', unsupported, 'error'); return; }
  const email = ($('email') || {}).value;
  const code = ($('code') || {}).value;
  const invite = ($('invite') || {}).value || '';
  if (!email || !email.trim()) { setStatus('err', T('Enter your email address.'), 'error'); return; }
  setStatus('err', '');
  const restore = busy(button, T('Waiting for your passkey'));
  try {
    const options = await postJSON('/webauthn/register/begin',
      { email: email.trim(), code: code ? code.trim() : '', invite: invite });
    options.challenge = b64urlToBuf(options.challenge);
    options.user.id = b64urlToBuf(options.user.id);
    for (const credential of options.excludeCredentials || []) credential.id = b64urlToBuf(credential.id);
    const created = await navigator.credentials.create({ publicKey: options });
    await postJSON('/webauthn/register/complete', {
      credential: {
        id: created.id, rawId: bufToB64url(created.rawId), type: created.type,
        clientExtensionResults: created.getClientExtensionResults ? created.getClientExtensionResults() : {},
        response: {
          clientDataJSON: bufToB64url(created.response.clientDataJSON),
          attestationObject: bufToB64url(created.response.attestationObject),
          transports: created.response.getTransports ? created.response.getTransports() : [],
        },
      },
    });
    location.href = document.body.dataset.after || '/';
  } catch (error) {
    restore();
    setStatus('err', passkeyError(error), 'error');
  }
}

async function passkeyAssertion(beginUrl, completeUrl) {
  const options = await postJSON(beginUrl, {});
  options.challenge = b64urlToBuf(options.challenge);
  for (const credential of options.allowCredentials || []) credential.id = b64urlToBuf(credential.id);
  const assertion = await navigator.credentials.get({ publicKey: options });
  const response = assertion.response;
  await postJSON(completeUrl, {
    credential: {
      id: assertion.id, rawId: bufToB64url(assertion.rawId), type: assertion.type,
      clientExtensionResults: assertion.getClientExtensionResults ? assertion.getClientExtensionResults() : {},
      response: {
        clientDataJSON: bufToB64url(response.clientDataJSON),
        authenticatorData: bufToB64url(response.authenticatorData),
        signature: bufToB64url(response.signature),
        userHandle: response.userHandle ? bufToB64url(response.userHandle) : null,
      },
    },
  });
}

async function doLogin(button) {
  const unsupported = passkeySupport();
  if (unsupported) { setStatus('err', unsupported, 'error'); return; }
  setStatus('err', '');
  const restore = busy(button, T('Waiting for your passkey'));
  try {
    await passkeyAssertion('/webauthn/login/begin', '/webauthn/login/complete');
    location.href = '/';
  } catch (error) {
    restore();
    setStatus('err', passkeyError(error), 'error');
  }
}

async function revealSecret(button) {
  const unsupported = passkeySupport();
  if (unsupported) { setStatus('copy-status', unsupported, 'error'); return; }
  setStatus('copy-status', '');
  const restore = busy(button, T('Waiting for your passkey'));
  try {
    await passkeyAssertion('/webauthn/reauth/begin', '/webauthn/reauth/complete');
    location.reload();
  } catch (error) {
    restore();
    setStatus('copy-status', passkeyError(error), 'error');
  }
}

// --- mailbox form ----------------------------------------------------------
const MAILBOX_FIELDS = ['address', 'secret', 'imap_host', 'imap_port', 'imap_security',
  'imap_username', 'smtp_host', 'smtp_port', 'smtp_security', 'smtp_username',
  'auth', 'oauth_provider', 'oauth_client_id', 'oauth_client_secret', 'oauth_tenant',
  'verify_ssl', 'sieve', 'sieve_host', 'sieve_port', 'sieve_security',
  'connection_id', 'account_id'];

async function detectSettings(button) {
  const address = ($('address') || {}).value;
  if (!address || !address.trim()) {
    setStatus('probe', T('Enter the address first.'), 'error');
    return;
  }
  const restore = busy(button, T('Looking up'));
  setStatus('probe', T('Looking up this provider...'), 'busy');
  try {
    const found = await postJSON('/discover', { address: address.trim() });
    if (!found.found) {
      setStatus('probe', T('No published settings for this domain. Fill the servers in by hand.'), 'error');
      return;
    }
    const settings = found.settings;
    const assign = { imap_host: settings.imap_host, imap_port: settings.imap_port,
      imap_security: settings.imap_security, smtp_host: settings.smtp_host,
      smtp_port: settings.smtp_port, smtp_security: settings.smtp_security };
    for (const key in assign) { const node = $(key); if (node && assign[key] != null) setField(node, assign[key]); }
    const source = settings.provider_name ? (settings.provider_name + ', ' + settings.source) : settings.source;
    setStatus('probe', T('Settings filled in ({source}). Now enter the password.', { source: source }), 'ok');
    const note = $('provider_note');
    if (note) {
      const notes = (settings.notes || []).join(' ');
      note.textContent = notes;
      note.hidden = !notes;
    }
  } catch (error) {
    setStatus('probe', error.message, 'error');
  } finally {
    restore();
  }
}

async function testMailbox(button) {
  const restore = busy(button, T('Testing'));
  setStatus('probe', T('Connecting to IMAP and SMTP. This can take up to a minute.'), 'busy');
  try {
    const result = await postJSON('/test', fields(MAILBOX_FIELDS));
    setStatus('probe', result.message, result.ok ? 'ok' : 'error');
  } catch (error) {
    setStatus('probe', error.message, 'error');
  } finally {
    restore();
  }
}

function onAuthChange() {
  const select = $('auth');
  if (!select) return;
  const oauth = select.value === 'xoauth2';
  const panel = $('oauth_fields');
  if (panel) panel.hidden = !oauth;
  const label = $('secret_label_text');
  if (label) label.textContent = oauth ? T('OAuth refresh token') : T('Password');
}

// --- calendar form ---------------------------------------------------------
const CALENDAR_FIELDS = ['address', 'secret', 'url', 'username', 'timezone', 'default_calendar',
  'default_task_list', 'connection_id', 'calendar_id'];

// Offer what the server listed as choices for a default (calendar, task list).
function fillPicker(id, items, blank) {
  const picker = $(id);
  if (!picker || !(items || []).length) return;
  picker.innerHTML = '';
  const empty = document.createElement('option');
  empty.value = ''; empty.textContent = blank;
  picker.appendChild(empty);
  for (const item of items) {
    const option = document.createElement('option');
    option.value = item.name;
    option.textContent = item.read_only ? T('{name} (read-only on the server)', { name: item.name }) : item.name;
    picker.appendChild(option);
  }
  picker.hidden = false;
  const wrapper = $(id + '_label');
  if (wrapper) wrapper.hidden = false;
}

async function testCalendar(button) {
  const restore = busy(button, T('Testing'));
  setStatus('probe', T('Connecting to the CalDAV server...'), 'busy');
  try {
    const payload = fields(CALENDAR_FIELDS);
    const link = $('password_from');
    payload.password_from = link && link.checked ? link.value : '';
    const result = await postJSON('/test-calendar', payload);
    setStatus('probe', result.message, result.ok ? 'ok' : 'error');
    if (result.ok) {
      fillPicker('default_calendar_pick', result.calendars, T('(first calendar)'));
      fillPicker('default_task_list_pick', result.task_lists, T('(first task list)'));
    }
  } catch (error) {
    setStatus('probe', error.message, 'error');
  } finally {
    restore();
  }
}

const CONTACTS_FIELDS = ['address', 'secret', 'url', 'username', 'connection_id', 'contacts_id'];

async function testContacts(button) {
  const restore = busy(button, T('Testing'));
  setStatus('probe', T('Connecting to the CardDAV server...'), 'busy');
  try {
    const payload = fields(CONTACTS_FIELDS);
    const link = $('password_from');
    payload.password_from = link && link.checked ? link.value : '';
    const result = await postJSON('/test-contacts', payload);
    setStatus('probe', result.message, result.ok ? 'ok' : 'error');
  } catch (error) {
    setStatus('probe', error.message, 'error');
  } finally {
    restore();
  }
}

// --- share form ------------------------------------------------------------
const SHARE_FIELDS = ['host', 'share', 'url', 'folder', 'username', 'secret', 'connection_id',
  'share_id'];

async function testShare(button) {
  const restore = busy(button, T('Testing'));
  setStatus('probe', T('Testing'), 'busy');
  try {
    const payload = fields(SHARE_FIELDS);
    const protocol = document.querySelector('input[name="protocol"]:checked')
      || document.querySelector('input[name="protocol"][type="hidden"]');
    payload.protocol = protocol ? protocol.value : 'smb';
    const result = await postJSON('/test-share', payload);
    setStatus('probe', result.message, result.ok ? 'ok' : 'error');
  } catch (error) {
    setStatus('probe', error.message, 'error');
  } finally {
    restore();
  }
}

// --- FreshRSS form ---------------------------------------------------------
const FEED_FIELDS = ['url', 'username', 'secret', 'connection_id', 'feed_id'];

async function testFeed(button) {
  const restore = busy(button, T('Testing'));
  setStatus('probe', T('Testing'), 'busy');
  try {
    const result = await postJSON('/test-feed', fields(FEED_FIELDS));
    setStatus('probe', result.message, result.ok ? 'ok' : 'error');
  } catch (error) {
    setStatus('probe', error.message, 'error');
  } finally {
    restore();
  }
}

// --- copy ------------------------------------------------------------------
async function copyValue(button) {
  const source = $(button.dataset.copy);
  if (!source) return;
  const text = source.textContent.trim();
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const area = document.createElement('textarea');
      area.value = text; area.setAttribute('readonly', '');
      area.style.position = 'absolute'; area.style.left = '-9999px';
      document.body.appendChild(area); area.select();
      document.execCommand('copy'); document.body.removeChild(area);
    }
    setStatus('copy-status', T('Copied.'), 'ok');
    button.classList.add('copied');
    setTimeout(() => button.classList.remove('copied'), 1600);
  } catch (error) {
    setStatus('copy-status', T('Could not copy. Select the text and copy it by hand.'), 'error');
  }
}

// --- timestamps ------------------------------------------------------------
function daysFromToday(moment) {
  const midnight = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  return Math.round((midnight(moment) - midnight(new Date())) / 86400000);
}

// Today, tomorrow and yesterday by name, a weekday within the week ahead, a
// date beyond: in the language of the page and the reader's time zone.
function relativeDay(moment) {
  const days = daysFromToday(moment);
  if (Math.abs(days) <= 1 && typeof Intl.RelativeTimeFormat === 'function') {
    return new Intl.RelativeTimeFormat(PAGE_LANG, { numeric: 'auto' }).format(days, 'day');
  }
  if (days > 1 && days < 7) return moment.toLocaleDateString(PAGE_LANG, { weekday: 'long' });
  return moment.toLocaleDateString(PAGE_LANG, { weekday: 'short', day: 'numeric', month: 'short' });
}

// data-ts-part asks for one piece of the moment (the postmark prints the day,
// the month and the time on separate lines); without it, the full date and time.
function localiseTimestamps(root) {
  for (const cell of (root || document).querySelectorAll('[data-ts]:not([data-local])')) {
    const ms = Number(cell.getAttribute('data-ts')) * 1000;
    if (Number.isNaN(ms)) continue;
    const moment = new Date(ms);
    const part = cell.getAttribute('data-ts-part');
    if (part === 'day') {
      cell.textContent = String(moment.getDate()).padStart(2, '0');
    } else if (part === 'month') {
      cell.textContent = moment.toLocaleDateString(PAGE_LANG, { month: 'short', year: 'numeric' });
    } else if (part === 'date') {
      cell.textContent = moment.toLocaleDateString(PAGE_LANG, { day: 'numeric', month: 'long', year: 'numeric' });
    } else if (part === 'time') {
      cell.textContent = moment.toLocaleTimeString(PAGE_LANG, { hour: '2-digit', minute: '2-digit' });
    } else if (part === 'weekday-time') {
      cell.textContent = moment.toLocaleString(PAGE_LANG, { weekday: 'short', hour: '2-digit', minute: '2-digit' });
    } else if (part === 'relday') {
      cell.textContent = relativeDay(moment);
    } else if (part === 'relday-time') {
      // A moment this week: the hour alone today, the day and the hour before.
      const clock = moment.toLocaleTimeString(PAGE_LANG, { hour: '2-digit', minute: '2-digit' });
      cell.textContent = daysFromToday(moment) === 0 ? clock : relativeDay(moment) + ' ' + clock;
    } else {
      cell.textContent = moment.toLocaleString(PAGE_LANG);
    }
  }
}

// The activity register, one day at a time: a heading row for each day, in
// the reader's own time zone, and the time alone on each call. Without
// scripting every row keeps its full date.
function groupByDay() {
  for (const list of document.querySelectorAll('ul.calls')) regroup(list);
}

function regroup(list) {
  for (const head of list.querySelectorAll(':scope > li.day-head')) head.remove();
  let last = '';
  for (const item of Array.from(list.children)) {
    const cell = item.querySelector('[data-ts]');
    const ms = cell ? Number(cell.getAttribute('data-ts')) * 1000 : NaN;
    if (Number.isNaN(ms)) continue;
    const moment = new Date(ms);
    const day = moment.toLocaleDateString(PAGE_LANG, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
    if (day !== last) {
      const head = document.createElement('li');
      head.className = 'day-head';
      head.textContent = day;
      list.insertBefore(head, item);
      last = day;
    }
    if (!cell.hasAttribute('data-local')) {
      cell.setAttribute('data-local', '');
      cell.textContent = moment.toLocaleTimeString(PAGE_LANG, { hour: '2-digit', minute: '2-digit' });
      cell.title = moment.toLocaleString(PAGE_LANG);
    }
  }
}

// The live activity log: the page asks for the calls written since it last
// looked, and the gateway answers as soon as one is (or after 25 seconds of
// nothing). The filters apply as they change. Paused, or in a hidden tab, it
// stops asking.
function liveLog() {
  const list = $('live-list');
  const form = $('live-filters');
  if (!list || !form || !window.fetch) return;
  const toggle = $('live-toggle');
  const empty = $('live-empty');
  const more = $('live-more');
  const reset = $('live-reset');
  const limit = Number(list.dataset.limit) || 100;
  const MAX_ROWS = 1000;
  let cursor = list.dataset.cursor || '';
  let paused = false;
  let generation = 0;
  let controller = null;
  form.classList.add('auto');
  toggle.hidden = false;
  const facets = form.querySelector('.act-facets');
  const picked = form.querySelector('.facet-picked');
  // On a small screen the filters fold under one line, above the calls.
  if (facets && !window.matchMedia('(min-width: 64rem)').matches) facets.open = false;
  function counted(counts) {
    if (counts) {
      for (const box of form.querySelectorAll('input[type="checkbox"]')) {
        const count = (counts[box.name] || {})[box.value] || 0;
        const label = box.closest('.facet-item');
        const cell = label && label.querySelector('.facet-count');
        if (cell) cell.textContent = count.toLocaleString(PAGE_LANG);
        if (label) label.classList.toggle('is-zero', !count && !box.checked);
      }
    }
    if (picked) {
      const total = form.querySelectorAll('input[type="checkbox"]:checked').length;
      picked.textContent = String(total);
      picked.hidden = !total;
    }
  }

  const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
  function query(extra) {
    const params = new URLSearchParams(new FormData(form));
    for (const [key, value] of Object.entries(extra || {})) params.set(key, value);
    for (const key of Array.from(params.keys())) if (!params.get(key)) params.delete(key);
    return params;
  }
  function state(name) {
    toggle.dataset.state = name;
    toggle.querySelector('.live-text').textContent =
      { live: 'Live', paused: 'Paused', offline: 'Reconnecting' }[name];
    toggle.setAttribute('aria-pressed', name === 'paused' ? 'true' : 'false');
  }
  function rows(html) {
    const holder = document.createElement('template');
    holder.innerHTML = html;
    return Array.from(holder.content.children);
  }
  function showEmpty() {
    empty.hidden = list.querySelector(':scope > li:not(.day-head)') !== null;
  }
  function trim() {
    const items = list.querySelectorAll(':scope > li:not(.day-head)');
    for (let i = MAX_ROWS; i < items.length; i++) items[i].remove();
    if (items.length > MAX_ROWS) more.hidden = false;
  }
  function prepend(html) {
    const items = rows(html);
    if (!items.length) return;
    const top = list.getBoundingClientRect().top + window.scrollY;
    const reading = window.scrollY > top;
    const height = document.documentElement.scrollHeight;
    const first = list.firstChild;
    for (const item of items) {
      item.classList.add('fresh');
      list.insertBefore(item, first);
      setTimeout(() => item.classList.remove('fresh'), 2600);
    }
    localiseTimestamps(list);
    regroup(list);
    trim();
    showEmpty();
    // Someone reading further down keeps their place.
    if (reading) window.scrollBy(0, document.documentElement.scrollHeight - height);
  }
  async function getJSON(params, signal) {
    const response = await fetch('/logs/feed?' + params, {
      signal, credentials: 'same-origin', headers: { Accept: 'application/json' },
    });
    if (response.status === 401) { location.reload(); throw new Error('signed out'); }
    if (response.status === 204) return null;
    if (!response.ok) throw new Error('HTTP ' + response.status);
    return response.json();
  }
  async function follow() {
    const mine = generation;
    let failures = 0;
    while (mine === generation) {
      if (paused || document.hidden) { await sleep(700); continue; }
      controller = new AbortController();
      try {
        const data = await getJSON(query({ cursor, wait: '1' }), controller.signal);
        if (mine !== generation) return;
        failures = 0;
        state('live');
        if (!data) continue;
        if (data.reset) { reload(); return; }
        cursor = data.cursor;
        if (data.html) prepend(data.html);
      } catch (error) {
        if (mine !== generation) return;
        if (error.name === 'AbortError') continue;
        failures += 1;
        state('offline');
        await sleep(Math.min(30000, 1000 * 2 ** failures));
      }
    }
  }
  async function reload() {
    generation += 1;
    if (controller) controller.abort();
    const params = query({ limit: String(limit) });
    history.replaceState(null, '', '/logs' + (query().toString() ? '?' + query() : ''));
    reset.classList.toggle('is-hidden', !query().toString());
    list.setAttribute('aria-busy', 'true');
    try {
      const data = await getJSON(params);
      list.replaceChildren(...rows(data.html));
      cursor = data.cursor;
      more.hidden = !data.more;
      const text = empty.querySelector('span');
      if (text) text.textContent = query().toString() ? T('No call matches these filters.') : T('No call yet.');
      localiseTimestamps(list);
      regroup(list);
      showEmpty();
      counted(data.counts);
      document.dispatchEvent(new CustomEvent('calls:replaced'));
    } catch (error) {
      state('offline');
    } finally {
      list.removeAttribute('aria-busy');
    }
    follow();
  }
  let typing = null;
  form.addEventListener('input', function (event) {
    if (event.target.name !== 'q') return;
    clearTimeout(typing);
    typing = setTimeout(reload, 300);
  });
  form.addEventListener('change', function (event) {
    if (event.target.name !== 'q') reload();
  });
  form.addEventListener('submit', function (event) { event.preventDefault(); reload(); });
  reset.addEventListener('click', function (event) {
    event.preventDefault();
    for (const field of form.elements) {
      if (field.type === 'checkbox') field.checked = false;
      else if (field.name) field.value = '';
    }
    reload();
  });
  toggle.addEventListener('click', function () {
    paused = !paused;
    state(paused ? 'paused' : 'live');
    if (paused && controller) controller.abort();
  });
  more.addEventListener('click', async function (event) {
    event.preventDefault();
    const shown = list.querySelectorAll(':scope > li:not(.day-head)');
    const cell = shown.length ? shown[shown.length - 1].querySelector('[data-ts]') : null;
    if (!cell) return;
    const restore = busy(more, 'Loading');
    try {
      const data = await getJSON(query({ before: cell.getAttribute('data-ts'), limit: '100' }));
      for (const item of rows(data.html)) list.appendChild(item);
      localiseTimestamps(list);
      regroup(list);
      more.hidden = !data.more;
    } catch (error) {
      state('offline');
    } finally {
      restore();
    }
  });
  follow();
}

// A period (the activity page, the chart of the mail received): a preset
// shows at once, dates pick "Dates".
function periodBar() {
  for (const form of document.querySelectorAll('form[data-auto]')) {
    form.classList.add('auto');
    form.addEventListener('change', function (event) {
      const target = event.target;
      if (target.type === 'date') {
        const custom = form.querySelector('input[name="period"][value="custom"]');
        if (custom) custom.checked = true;
        return;
      }
      if (target.type === 'radio' && target.value !== 'custom') form.requestSubmit();
    });
  }
}

// Rules as a form (the Filters page): add, remove and move rules, their
// branches (else if, otherwise), conditions, values and actions; offer only
// the comparisons a field takes, and the boxes it needs. New parts take ids
// no other part has.
function ruleSheets() {
  let made = 0;
  const fresh = (letter) => letter + Date.now().toString(36) + (made++).toString(36);
  function build(sheet, name, ids) {
    const template = sheet.querySelector('template[data-template="' + name + '"]');
    let html = template.innerHTML;
    for (const key of Object.keys(ids)) html = html.split(key).join(ids[key]);
    const box = document.createElement('div');
    box.innerHTML = html.trim();
    return box.firstElementChild;
  }
  function syncCond(row) {
    const field = row.querySelector('[data-field]').value;
    const op = row.querySelector('[data-op]');
    const sieve = field === 'sieve';
    let first = null;
    for (const option of op.options) {
      const fits = (option.dataset.fields || '').split(' ').includes(field);
      option.hidden = !fits;
      option.disabled = !fits;
      if (fits && !first) first = option;
    }
    if (first && (op.selectedOptions.length === 0 || op.selectedOptions[0].disabled)) op.value = first.value;
    op.hidden = sieve;
    for (const node of row.querySelectorAll('[data-show]')) node.hidden = node.dataset.show !== field;
    const values = row.querySelector('[data-values]');
    values.hidden = sieve || op.value.endsWith('exists');
    values.querySelector('[data-add="value"]').hidden = field === 'size';
    for (const input of values.querySelectorAll('.cond-value')) {
      input.inputMode = field === 'size' ? 'numeric' : 'text';
    }
    fit(row.querySelector('.cond-sieve'));
  }
  // A box of Sieve or a comment as tall as its text, where the browser does
  // not size it by itself (field-sizing).
  function fit(area) {
    if (area.hidden || CSS.supports('field-sizing', 'content')) return;
    area.style.height = 'auto';
    area.style.height = (area.scrollHeight + area.offsetHeight - area.clientHeight) + 'px';
  }
  function syncAct(row) {
    const kind = row.querySelector('[data-kind]').value;
    const value = row.querySelector('.act-value');
    value.hidden = !['move', 'copy', 'tag'].includes(kind);
    row.querySelector('.act-sieve').hidden = kind !== 'sieve';
    fit(row.querySelector('.act-sieve'));
    if (kind === 'tag') {
      value.removeAttribute('list');
      value.placeholder = value.dataset.tag;
    } else {
      value.setAttribute('list', value.dataset.list);
      value.placeholder = value.dataset.folder;
    }
  }
  // "For every message" needs no condition: the conditions hide.
  function syncMatch(select) {
    const branch = select.closest('[data-branch]');
    const always = select.value === 'always';
    branch.querySelector(':scope > [data-rows="cond"]').hidden = always;
    branch.querySelector(':scope > [data-add="cond"]').hidden = always;
    return always;
  }
  function sync(root) {
    for (const row of root.querySelectorAll('[data-cond]')) syncCond(row);
    for (const row of root.querySelectorAll('[data-act]')) syncAct(row);
    for (const select of root.querySelectorAll('[data-match]')) syncMatch(select);
    for (const area of root.querySelectorAll('.rule-comment')) fit(area);
  }
  for (const sheet of document.querySelectorAll('[data-rule-sheet]')) {
    const list = sheet.querySelector('[data-items]');
    function addRow(branch, kind) {
      const ids = {__I__: branch.dataset.key};
      ids[kind === 'cond' ? '__C__' : '__A__'] = fresh(kind === 'cond' ? 'c' : 'a');
      const row = build(sheet, kind, ids);
      branch.querySelector(':scope > [data-rows="' + kind + '"]').append(row);
      sync(row);
      return row;
    }
    sheet.classList.add('live');
    sync(sheet);
    sheet.addEventListener('input', function (event) {
      if (event.target.matches('.cond-sieve, .act-sieve, .rule-comment')) fit(event.target);
    });
    sheet.addEventListener('change', function (event) {
      const target = event.target;
      if (target.matches('[data-match]')) {
        const branch = target.closest('[data-branch]');
        const rows = branch.querySelector(':scope > [data-rows="cond"]');
        if (!syncMatch(target) && !rows.children.length) addRow(branch, 'cond');
        return;
      }
      const row = target.closest('[data-cond], [data-act]');
      if (row && row.matches('[data-cond]')) syncCond(row);
      if (row && row.matches('[data-act]')) syncAct(row);
    });
    sheet.addEventListener('click', function (event) {
      const button = event.target.closest('button[type="button"]');
      if (!button || !sheet.contains(button)) return;
      const card = button.closest('[data-item]');
      const add = button.dataset.add;
      if (add === 'rule') {
        const rule = build(sheet, 'rule', {__I__: fresh('r')});
        list.append(rule);
        sync(rule);
        rule.querySelector('.rule-name').focus();
      } else if (add === 'cond' || add === 'act') {
        addRow(button.closest('[data-branch]'), add).querySelector('select').focus();
      } else if (add === 'value') {
        const model = button.closest('[data-values]').querySelector('[data-value]');
        const box = model.cloneNode(true);
        const input = box.querySelector('input');
        input.value = '';
        button.before(box);
        input.focus();
      } else if (add === 'elsif' || add === 'else') {
        const item = card.querySelector('input[name="item"]').value;
        const part = build(sheet, add, {__I__: item, __B__: fresh('b')});
        const branches = card.querySelector('[data-branches]');
        const otherwise = branches.querySelector(':scope > [data-kind="else"]');
        if (add === 'elsif' && otherwise) otherwise.before(part); else branches.append(part);
        sync(part);
        part.querySelector('select').focus();
      } else if (button.dataset.move && card) {
        const other = button.dataset.move === 'up' ? card.previousElementSibling : card.nextElementSibling;
        if (!other) return;
        if (button.dataset.move === 'up') other.before(card); else other.after(card);
        button.focus();
      } else if (button.hasAttribute('data-remove')) {
        const part = button.closest('[data-value], [data-cond], [data-act], [data-orelse], [data-item]');
        const next = part.previousElementSibling || part.nextElementSibling;
        part.remove();
        const focus = next && (next.matches('input, select, textarea, button')
          ? next : next.querySelector('select, input:not([type="hidden"]), textarea'));
        if (focus) focus.focus();
      }
    });
  }
}

// The activity page: a call opens whole in a side panel. On a wide screen
// the panel stands beside the list, which stays in use (list and detail);
// on a smaller one it covers the page. Without scripting, or without
// <dialog>, a call opens in place under its row.
function callPanel() {
  const panel = $('call-panel');
  if (!panel || typeof panel.showModal !== 'function') return;
  const body = panel.querySelector('.drawer-body');
  const docked = panel.classList.contains('docked');
  const wide = window.matchMedia(docked ? '(min-width: 75rem)' : '(min-width: 100rem)');
  let current = null;
  function open(summary, chosen) {
    const detail = summary.parentElement.querySelector('.call-detail');
    if (!detail) return;
    body.replaceChildren(detail.cloneNode(true));
    if (current) current.classList.remove('is-current');
    current = summary.closest('li');
    if (current) current.classList.add('is-current');
    if (!panel.open) {
      if (wide.matches) panel.show(); else panel.showModal();
      // Opened by the page, not by a click: the focus stays where it was.
      if (!chosen && panel.contains(document.activeElement)) document.activeElement.blur();
    }
    const slot = body.querySelector('[data-response]');
    if (slot) showResponse(slot);
  }
  // Beside the list, a call is always open: the newest, until another is picked.
  function openFirst() {
    if (!docked || !wide.matches) return;
    const first = document.querySelector('#live-list details.call > summary');
    if (first) open(first, false);
    else if (panel.open) panel.close();
  }
  document.addEventListener('click', function (event) {
    const summary = event.target.closest('details.call > summary');
    if (!summary) return;
    event.preventDefault();
    open(summary, true);
  });
  document.addEventListener('calls:replaced', function () {
    if (current && document.contains(current)) return;
    if (panel.open && !panel.matches(':modal')) panel.close();
    openFirst();
  });
  wide.addEventListener('change', function () {
    if (panel.open) panel.close();
    openFirst();
  });
  // The answer of a call, fetched once when the call opens.
  const answers = new Map();
  async function showResponse(slot) {
    const url = slot.getAttribute('data-response');
    if (!answers.has(url)) {
      slot.setAttribute('aria-busy', 'true');
      slot.innerHTML = '<span class="spin" aria-hidden="true"></span>';
      try {
        const response = await fetch(url + '&fragment=1', {
          credentials: 'same-origin', headers: { Accept: 'application/json' },
        });
        if (response.status === 401) { location.reload(); return; }
        const data = await response.json();
        answers.set(url, data.html || '');
      } catch (error) {
        slot.removeAttribute('aria-busy');
        slot.textContent = T('Something went wrong.');
        return;
      }
    }
    slot.removeAttribute('aria-busy');
    slot.innerHTML = answers.get(url);
  }
  panel.addEventListener('click', function (event) {
    if (event.target === panel || event.target.closest('[data-close]')) panel.close();
  });
  panel.addEventListener('close', function () {
    if (current) current.classList.remove('is-current');
    current = null;
  });
  // Beside the list the panel is not modal: Escape closes it all the same.
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && panel.open && !panel.matches(':modal')) panel.close();
  });
  openFirst();
}

// --- wiring ----------------------------------------------------------------
const ACTIONS = {
  register: doRegister,
  login: doLogin,
  detect: detectSettings,
  'test-mailbox': testMailbox,
  'test-calendar': testCalendar,
  'test-contacts': testContacts,
  'test-share': testShare,
  'test-feed': testFeed,
  copy: copyValue,
  'reveal-secret': revealSecret,
};

document.addEventListener('click', function (event) {
  const trigger = event.target.closest('[data-action]');
  if (!trigger) return;
  const handler = ACTIONS[trigger.dataset.action];
  if (!handler) return;
  event.preventDefault();
  handler(trigger);
});

// --- the user menu closes when you click elsewhere, or press Escape ----------
document.addEventListener('click', function (event) {
  for (const menu of document.querySelectorAll('details.user-menu[open], details.pop[open]')) {
    if (!menu.contains(event.target)) menu.open = false;
  }
});
document.addEventListener('keydown', function (event) {
  if (event.key !== 'Escape') return;
  for (const menu of document.querySelectorAll('details.user-menu[open], details.pop[open]')) {
    menu.open = false;
    menu.querySelector('summary').focus();
  }
});

// --- mailbox form: show which settings apply --------------------------------
// Sending limits mean nothing for a mailbox the agent cannot send from, and
// attachments are read only for an indexed mailbox. The limits stay in the
// form (dimmed, still sent) so switching back does not lose them.
function onScopeChange() {
  const access = document.querySelector('input[name="access"]:checked');
  const limits = $('sending_limits');
  if (access && limits) {
    const sends = access.value === 'full';
    limits.toggleAttribute('data-inactive', !sends);
    const note = $('sending_limits_note');
    if (note) note.hidden = sends;
    const gate = $('connector_sending');
    if (gate) gate.hidden = !sends;
  }
  const index = $('index');
  for (const id of ['index_attachments_label', 'index_semantic_label']) {
    const label = $(id);
    if (index && label) label.toggleAttribute('data-inactive', !index.checked);
  }
  const files = $('index_attachments');
  const ocr = $('index_ocr_label');
  // A share has no switch for the attached files: OCR follows the index alone.
  if (index && ocr) {
    ocr.toggleAttribute('data-inactive', !(index.checked && (!files || files.checked)));
  }
}

// The calendar form: with a mailbox's password, the password field is not used.
function onPasswordLinkChange() {
  const link = $('password_from');
  const secret = $('secret');
  if (!link || !secret) return;
  secret.disabled = link.checked;
  secret.required = !link.checked && secret.dataset.required === '1';
  const label = $('secret_label');
  if (label) label.toggleAttribute('data-inactive', link.checked);
}

// --- long pages: mark the section on screen in the page index -----------------
// The current section is the last one whose top has passed the upper third of
// the window; at the very bottom of the page, the last one.
// A setup form in sections: one section shown at a time, picked in the list
// beside it. A field the browser refuses on sending brings its section
// back. Without scripting every section shows and the list jumps to them.
// A row of sections wider than the screen scrolls to the one shown.
function centreInBar(link) {
  const bar = link.parentElement;
  if (bar.scrollWidth <= bar.clientWidth) return;
  const offset = link.getBoundingClientRect().left - bar.getBoundingClientRect().left;
  bar.scrollLeft += offset - (bar.clientWidth - link.offsetWidth) / 2;
}

function sectionPages() {
  for (const link of document.querySelectorAll('.section-split > .section-nav > [aria-current]')) centreInBar(link);
}

function sectionForms() {
  document.querySelectorAll('form[data-sections]').forEach(function (form) {
    const nav = form.querySelector('.section-nav');
    if (!nav) return;
    const links = Array.from(nav.querySelectorAll('a[href^="#"]'));
    // Each link names the heading of its tile: show and hide the whole tile.
    const sections = links.map(function (link) {
      const mark = document.getElementById(link.getAttribute('href').slice(1));
      return mark && mark.closest('.section-body > .bento > *');
    });
    if (sections.some(function (section) { return !section; })) return;
    function show(index) {
      sections.forEach(function (section, k) { section.classList.toggle('is-shown', k === index); });
      links.forEach(function (link, k) {
        if (k === index) link.setAttribute('aria-current', 'true'); else link.removeAttribute('aria-current');
      });
      if (sections[index].tagName === 'DETAILS') sections[index].open = true;
      centreInBar(links[index]);
    }
    form.classList.add('js-one');
    const asked = links.findIndex(function (link) { return link.getAttribute('href') === location.hash; });
    const refused = sections.findIndex(function (section) { return section.querySelector('[aria-invalid="true"]'); });
    show(refused >= 0 ? refused : Math.max(0, asked));
    nav.addEventListener('click', function (event) {
      const link = event.target.closest('a');
      if (!link) return;
      event.preventDefault();
      show(links.indexOf(link));
      history.replaceState(null, '', link.getAttribute('href'));
    });
    window.addEventListener('hashchange', function () {
      const index = links.findIndex(function (link) { return link.getAttribute('href') === location.hash; });
      if (index >= 0) show(index);
    });
    // The browser reports every refused field, in order, then goes to the
    // first: show the section of the first one only.
    let reported = false;
    form.addEventListener('invalid', function (event) {
      if (reported) return;
      reported = true;
      window.setTimeout(function () { reported = false; }, 0);
      const index = sections.findIndex(function (section) { return section.contains(event.target); });
      if (index >= 0 && !sections[index].classList.contains('is-shown')) show(index);
    }, true);
  });
}

function watchSections() {
  const links = Array.from(document.querySelectorAll('.jump a[href^="#"]'));
  const pairs = links
    .map(function (link) { return [link, document.getElementById(link.getAttribute('href').slice(1))]; })
    .filter(function (pair) { return pair[1]; });
  if (!pairs.length) return;
  let queued = false;
  function mark() {
    queued = false;
    const line = window.innerHeight / 3;
    let current = null;
    for (const pair of pairs) {
      if (pair[1].getBoundingClientRect().top <= line) current = pair[0];
    }
    const bottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
    if (bottom) current = pairs[pairs.length - 1][0];
    for (const pair of pairs) {
      if (pair[0] === current) pair[0].setAttribute('aria-current', 'true');
      else pair[0].removeAttribute('aria-current');
    }
    // On a phone the index scrolls sideways: keep the marked link in view.
    const bar = current && current.parentElement;
    if (bar && bar.scrollWidth > bar.clientWidth) {
      bar.scrollLeft = Math.max(0, current.offsetLeft - (bar.clientWidth - current.offsetWidth) / 2);
    }
  }
  function queue() {
    if (queued) return;
    queued = true;
    window.requestAnimationFrame(mark);
  }
  window.addEventListener('scroll', queue, { passive: true });
  window.addEventListener('resize', queue);
  mark();
}

document.addEventListener('change', function (event) {
  if (event.target.id === 'auth') onAuthChange();
  if (event.target.name === 'access' || event.target.id === 'index'
      || event.target.id === 'index_attachments') onScopeChange();
  if (event.target.id === 'password_from') onPasswordLinkChange();
  if (event.target.id === 'default_calendar_pick' || event.target.id === 'default_task_list_pick') {
    const target = $(event.target.id.replace(/_pick$/, ''));
    if (target) target.value = event.target.value;
  }
});

document.addEventListener('submit', function (event) {
  const form = event.target;
  const submit = form.querySelector('[data-busy]');
  if (submit && !submit.disabled) busy(submit, submit.dataset.busy);
});

// --- admin: reload once the message counts are in -------------------------
function pollCounts() {
  const node = document.querySelector('[data-poll]');
  if (!node) return;
  const url = node.getAttribute('data-poll');
  let tries = 0;
  async function check() {
    tries += 1;
    try {
      const response = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
      const payload = await response.json();
      if (response.ok && payload.pending === 0) { window.location.reload(); return; }
    } catch (error) { /* the next try may get through */ }
    if (tries < 80) setTimeout(check, 3000);
  }
  setTimeout(check, 3000);
}

// --- admin: the index sections follow the reading -------------------------
// (and a scan of an inbox, a trial of rules: data-every sets how often, 10 s by default)
function followIndexes() {
  if (!document.querySelector('[data-refresh]')) return;
  function every() {
    const node = document.querySelector('[data-refresh]');
    return Number(node && node.getAttribute('data-every')) || 10000;
  }
  async function update() {
    const current = document.querySelector('[data-refresh]');
    if (!current) return;
    try {
      const response = await fetch(current.getAttribute('data-refresh'), {
        credentials: 'same-origin', headers: { Accept: 'text/html' },
      });
      if (response.ok) {
        const holder = document.createElement('div');
        holder.innerHTML = await response.text();
        const fresh = holder.firstElementChild;
        if (fresh) {
          current.replaceWith(fresh);
          localiseTimestamps();
          // Done reading, unless another part of the page still reads.
          if (!document.querySelector('[data-refresh]')) return;
        }
      }
    } catch (error) { /* the next try may get through */ }
    setTimeout(update, every());
  }
  setTimeout(update, every());
}

// A grid wider than the screen opens on its latest end: the right, or the
// left on a right-to-left page.
function toEnd() {
  document.querySelectorAll('.table-wrap.to-end').forEach(function (wrap) {
    if (wrap.scrollWidth <= wrap.clientWidth) return;
    var rtl = getComputedStyle(wrap).direction === 'rtl';
    wrap.scrollLeft = rtl ? -wrap.scrollWidth : wrap.scrollWidth;
  });
}

document.addEventListener('DOMContentLoaded', function () {
  localiseTimestamps();
  toEnd();
  groupByDay();
  liveLog();
  periodBar();
  ruleSheets();
  callPanel();
  pollCounts();
  followIndexes();
  onAuthChange();
  onScopeChange();
  onPasswordLinkChange();
  watchSections();
  sectionForms();
  sectionPages();
  // These panels render visible so the form still works without scripting;
  // hide them only once we know scripting is available to bring them back.
  for (const id of ['oauth_fields', 'default_calendar_pick_label', 'default_task_list_pick_label']) {
    const node = $(id);
    if (node && node.dataset.jsHidden === '1') node.hidden = true;
  }
});
"""


def _size_classes() -> str:
    """``v0``-``v100`` and ``w0``-``w100``: height and width in whole percent.

    Generated rather than written out: a chart has to express a magnitude, and
    with `style-src 'self'` an inline ``style`` attribute is not available.
    """
    heights = "".join(f".v{n}{{height:{n}%}}" for n in range(101))
    widths = "".join(f".w{n}{{width:{n}%}}" for n in range(101))
    return f"\n/* generated magnitude classes */\n{heights}\n{widths}\n"


APP_CSS += _size_classes()


def _fingerprint(content: str | bytes) -> str:
    data = content.encode() if isinstance(content, str) else content
    return hashlib.sha256(data).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Typefaces
# ---------------------------------------------------------------------------

FONT_DIR = Path(__file__).with_name("fonts")

# Served by name from /assets/fonts/; anything not in this table is a 404.
FONTS: dict[str, bytes] = {
    path.name: path.read_bytes() for path in sorted(FONT_DIR.glob("*.woff2"))
}
FONT_VERSIONS = {name: _fingerprint(data) for name, data in FONTS.items()}

# ---------------------------------------------------------------------------
# Favicon: the postmark of the masthead on a tile, as SVG for the browsers
# that take it, as ICO (16, 32 and 48 px) for the rest, and as a 180 px PNG
# for the home screen of iOS, which rounds the corners itself.
# ---------------------------------------------------------------------------

BRAND_DIR = Path(__file__).with_name("brand")

FAVICONS: dict[str, tuple[bytes, str]] = {
    name: ((BRAND_DIR / name).read_bytes(), media_type)
    for name, media_type in (
        ("favicon.svg", "image/svg+xml"),
        ("favicon.ico", "image/x-icon"),
        ("apple-touch-icon.png", "image/png"),
    )
}
FAVICON_VERSIONS = {name: _fingerprint(data) for name, (data, _) in FAVICONS.items()}

# The subsets Fontsource cuts these variable fonts into: Latin, then the rest
# of Latin Extended (and Vietnamese for Inter), so a page in English or French
# loads one file per face.
_LATIN = (
    "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,"
    "U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,"
    "U+FEFF,U+FFFD"
)
_LATIN_EXT = (
    "U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,"
    "U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,"
    "U+2113,U+2C60-2C7F,U+A720-A7FF"
)


_VIETNAMESE = (
    "U+0102-0103,U+0110-0111,U+0128-0129,U+0168-0169,U+01A0-01A1,U+01AF-01B0,"
    "U+0300-0301,U+0303-0304,U+0308-0309,U+0323,U+0329,U+1EA0-1EF9,U+20AB"
)


def _font_faces() -> str:
    faces = []
    for family, stem, weights, subsets in (
        ("Inter", "inter", "100 900",
         (("vietnamese", _VIETNAMESE), ("latin-ext", _LATIN_EXT), ("latin", _LATIN))),
        ("Atkinson Hyperlegible Mono", "atkinson-hyperlegible-mono", "200 800",
         (("latin-ext", _LATIN_EXT), ("latin", _LATIN))),
    ):
        for subset, ranges in subsets:
            name = f"{stem}-{subset}-wght-normal.woff2"
            if name not in FONTS:
                continue  # the system fallback in --font / --mono takes over
            faces.append(
                f'@font-face {{ font-family: "{family}"; font-style: normal; '
                f"font-weight: {weights}; font-display: swap; "
                f'src: url("/assets/fonts/{name}?v={FONT_VERSIONS[name]}") format("woff2"); '
                f"unicode-range: {ranges}; }}"
            )
    return "/* typefaces */\n" + "\n".join(faces) + "\n"


APP_CSS = _font_faces() + APP_CSS

CSS_VERSION = _fingerprint(APP_CSS)
JS_VERSION = _fingerprint(APP_JS)
