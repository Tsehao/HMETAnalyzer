// GENERATED from app/theme/tokens.json by hmet_analyzer.app.theme.generate — do not edit
pragma Singleton
import QtQuick

QtObject {
    id: root

    property string themeName: "light"

    readonly property QtObject _light: QtObject {
        readonly property color bgCanvas: "#F7F7F8"
        readonly property color bgSurface: "#FFFFFF"
        readonly property color bgSubtle: "#F1F2F4"
        readonly property color bgHover: "#F1F2F4"
        readonly property color borderDefault: "#E3E5E8"
        readonly property color borderStrong: "#CDD1D6"
        readonly property color textPrimary: "#111827"
        readonly property color textSecondary: "#4B5563"
        readonly property color textMuted: "#6B7280"
        readonly property color textDisabled: "#9CA3AF"
        readonly property color textOnPrimary: "#FFFFFF"
        readonly property color primary: "#1F2937"
        readonly property color primaryHover: "#374151"
        readonly property color primarySubtle: "#EEF0F3"
        readonly property color primaryBorder: "#CBD2DA"
        readonly property color success: "#107C10"
        readonly property color successSubtle: "#F1F8F1"
        readonly property color warning: "#BC4B09"
        readonly property color warningSubtle: "#FDF6F0"
        readonly property color warningText: "#BC4B09"
        readonly property color textOnWarning: "#242424"
        readonly property color danger: "#C50F1F"
        readonly property color dangerSubtle: "#FDF3F4"
        readonly property color stageBg: "#0B0F14"
        readonly property color dataFixation: "#1F7A63"
        readonly property color dataSaccade: "#F59E0B"
        readonly property color dataBlink: "#64748B"
        readonly property color data1: "#0EA5E9"
        readonly property color data2: "#F43F5E"
        readonly property color data3: "#10B981"
        readonly property color data4: "#F97316"
        readonly property color data5: "#A855F7"
        readonly property color data6: "#EAB308"
        readonly property color data7: "#14B8A6"
        readonly property color data8: "#EC4899"
    }

    // Colour set in use. Select a dark set here later (for example `_dark`);
    // components only read the flat colour properties below.
    readonly property QtObject _palette: _light

    // Colours
    readonly property color bgCanvas: _palette.bgCanvas
    readonly property color bgSurface: _palette.bgSurface
    readonly property color bgSubtle: _palette.bgSubtle
    readonly property color bgHover: _palette.bgHover
    readonly property color borderDefault: _palette.borderDefault
    readonly property color borderStrong: _palette.borderStrong
    readonly property color textPrimary: _palette.textPrimary
    readonly property color textSecondary: _palette.textSecondary
    readonly property color textMuted: _palette.textMuted
    readonly property color textDisabled: _palette.textDisabled
    readonly property color textOnPrimary: _palette.textOnPrimary
    readonly property color primary: _palette.primary
    readonly property color primaryHover: _palette.primaryHover
    readonly property color primarySubtle: _palette.primarySubtle
    readonly property color primaryBorder: _palette.primaryBorder
    readonly property color success: _palette.success
    readonly property color successSubtle: _palette.successSubtle
    readonly property color warning: _palette.warning
    readonly property color warningSubtle: _palette.warningSubtle
    readonly property color warningText: _palette.warningText
    readonly property color textOnWarning: _palette.textOnWarning
    readonly property color danger: _palette.danger
    readonly property color dangerSubtle: _palette.dangerSubtle
    readonly property color stageBg: _palette.stageBg
    readonly property color dataFixation: _palette.dataFixation
    readonly property color dataSaccade: _palette.dataSaccade
    readonly property color dataBlink: _palette.dataBlink
    readonly property color data1: _palette.data1
    readonly property color data2: _palette.data2
    readonly property color data3: _palette.data3
    readonly property color data4: _palette.data4
    readonly property color data5: _palette.data5
    readonly property color data6: _palette.data6
    readonly property color data7: _palette.data7
    readonly property color data8: _palette.data8

    // Typography
    function _pickFont(candidates) { const installed = Qt.fontFamilies(); for (const f of candidates) { if (installed.indexOf(f) >= 0) return f; } return candidates[0]; }
    readonly property var fontFamilies: ["Nunito", "Resource Han Rounded CN", "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Noto Sans SC", "sans-serif"]
    readonly property string fontFamily: _pickFont(fontFamilies)
    readonly property var fontDisplayFamilies: ["Nunito", "Resource Han Rounded CN", "Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Noto Sans SC", "sans-serif"]
    readonly property string fontDisplay: _pickFont(fontDisplayFamilies)
    readonly property var fontMonoFamilies: ["JetBrains Mono", "Cascadia Mono", "Consolas", "Resource Han Rounded CN", "Microsoft YaHei UI", "monospace"]
    readonly property string fontMono: _pickFont(fontMonoFamilies)
    readonly property int fsCaption: 12
    readonly property int fsLabel: 13
    readonly property int fsBody: 14
    readonly property int fsSection: 16
    readonly property int fsCardTitle: 20
    readonly property int fsPageTitle: 24
    readonly property int fsKpi: 32

    // Language-aware semantic typography
    property string uiLanguage: "en"
    readonly property bool isChinese: uiLanguage.toLowerCase().indexOf("zh") === 0
    readonly property int fsMicro: isChinese ? 12 : 11
    readonly property int fsControl: isChinese ? 14 : 13
    readonly property int fsControlSm: isChinese ? 13 : 12
    readonly property int fsTableCell: isChinese ? 14 : 13
    readonly property int fsTableHeader: isChinese ? 13 : 12
    readonly property int fsHelper: isChinese ? 13 : 12
    readonly property int weightRegular: isChinese ? Font.Medium : Font.Normal
    readonly property int weightMedium: Font.Medium
    readonly property int weightSemibold: Font.DemiBold
    readonly property int weightBold: Font.Bold
    readonly property int weightPageTitle: isChinese ? Font.Bold : Font.DemiBold
    readonly property real lhTight: isChinese ? 1.35 : 1.25
    readonly property real lhNormal: isChinese ? 1.50 : 1.40
    readonly property real lhRelaxed: isChinese ? 1.60 : 1.45
    readonly property real trackingPageTitle: isChinese ? 0.2 : -0.35
    readonly property real trackingGroup: isChinese ? 0.3 : 0.7
    readonly property int groupCapitalization: isChinese ? Font.MixedCase : Font.AllUppercase

    // Space
    readonly property int sp1: 4
    readonly property int sp2: 8
    readonly property int sp3: 12
    readonly property int sp4: 16
    readonly property int sp5: 20
    readonly property int sp6: 24
    readonly property int sp8: 32

    // Radius
    readonly property int rXs: 4
    readonly property int rSm: 6
    readonly property int rMd: 8
    readonly property int rLg: 12
    readonly property int rPill: 999

    // Shell sizes
    readonly property int sidebarW: 176
    readonly property int sidebarWCollapsed: 64
    readonly property int topbarH: 52
    readonly property int recordsW: 200
    readonly property int inspectorW: 320

    // Elevation (floating layers only) and focus ring
    readonly property QtObject shadowPopover: QtObject {
        readonly property int x: 0
        readonly property int y: 4
        readonly property int blur: 16
        readonly property int spread: 0
        readonly property color color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.0800)
    }
    readonly property QtObject shadowDialog: QtObject {
        readonly property int x: 0
        readonly property int y: 12
        readonly property int blur: 32
        readonly property int spread: 0
        readonly property color color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.1200)
    }
    readonly property QtObject focusRing: QtObject {
        readonly property int gap: 2
        readonly property int width: 2
        readonly property color color: root.primary
        readonly property color gapColor: root.bgSurface
    }

    // Motion. Optional decorative animations honour reduceMotion (see dur()).
    property bool reduceMotion: false

    readonly property QtObject motion: QtObject {
        readonly property int instant: 80
        readonly property int fast: 120
        readonly property int base: 200
        readonly property int page: 240
        readonly property int emphasis: 360
        readonly property int countMax: 600
        readonly property int loopShimmer: 1200
        readonly property int loopPulse: 1600
        readonly property int loopSweep: 6000
        readonly property int loopOrbit: 8000
        readonly property int stagger: 30
        readonly property int staggerMax: 8
        readonly property int toastHide: 4000
        readonly property int doneReset: 1500
        readonly property int fadeReduced: 150
        readonly property int trail: 280
    }

    readonly property QtObject easing: QtObject {
        readonly property var standard: [0.2, 0.8, 0.2, 1.0, 1, 1]
        readonly property var decelerate: [0, 0, 0.2, 1.0, 1, 1]
        readonly property var accelerate: [0.4, 0, 1, 1, 1, 1]
        readonly property var emphasized: [0.3, 0, 0, 1, 1, 1]
        readonly property var spring: [0.34, 1.35, 0.64, 1, 1, 1]
        readonly property var expand: [0.32, 0.72, 0, 1, 1, 1]
    }

    // Reduced motion keeps state changes and short fades but drops movement.
    // move(): position and scale; 0 when reduceMotion is on.
    function move(ms) { return reduceMotion ? 0 : ms }
    // fade(): opacity; at most motion.fadeReduced when reduceMotion is on.
    function fade(ms) { return reduceMotion ? Math.min(ms, motion.fadeReduced) : ms }
    // dur(): decorative animations that are simply switched off (same as
    // move()). Essential feedback (colour changes, progress values) must use
    // the raw motion values instead.
    function dur(ms) { return reduceMotion ? 0 : ms }
}
