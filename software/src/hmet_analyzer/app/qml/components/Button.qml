import QtQuick
import QtQuick.Shapes
import Theme

// Button (components.css .btn, sheet section 1).
// variant: primary | secondary | muted | ghost | danger | danger-outline (destructive but not the main action: red text and outline on white) | success (the "confirmed" colour, for accepting a result) | inverse (light fill for dark surfaces, e.g. the tour dim). size: sm (30 px) | md (36 px) | lg (44 px).
// `loading` swaps the icon for a spinner and keeps the label; clicks are ignored while loading.
// `blocked`: the workflow is not ready for this action yet. The button looks muted with a lock
// icon but stays clickable, so the click can explain what to do first (GuardHint).
Item {
    id: root

    property string variant: "primary"
    property string size: "md"
    property string text: ""
    property string icon: ""
    property bool block: false
    property int fixedHeight: 0      // > 0 replaces the size height, for example for a label on two lines
    property bool loading: false
    property bool blocked: false
    // > 0 replaces the size's label size (and grows the icon with it), for a button that
    // must read larger than its height class, e.g. the main review actions.
    property int labelPixelSize: 0
    property int iconSpacing: 8      // gap between the icon and the label
    // Fill of the success variant; the AOI review sets the confidence green.
    property color successColor: Theme.success

    // Gallery hooks: force a look without real pointer or keyboard input.
    property bool forceHover: false
    property bool forcePressed: false
    property bool forceFocus: false

    signal clicked()

    // Variant used for the colours: a blocked button always looks muted.
    readonly property string look: blocked ? "muted" : variant
    readonly property bool solid: look === "primary" || look === "danger" || look === "success" || look === "inverse"
    readonly property bool down: enabled && (tap.pressed || forcePressed)
    readonly property bool hot: enabled && (hover.hovered || forceHover)
    readonly property bool windowLive: Window.window ? Window.window.visibility !== Window.Minimized : true
    readonly property int controlHeight: fixedHeight > 0 ? fixedHeight : size === "sm" ? 30 : (size === "lg" ? 44 : 36)
    readonly property int padX: size === "sm" ? 10 : 14
    readonly property int labelSize: labelPixelSize > 0 ? labelPixelSize
        : size === "sm" ? Theme.fsControlSm : (size === "lg" ? Theme.fsBody : Theme.fsControl)
    readonly property int iconSize: labelPixelSize > 0 ? Math.max(16, labelPixelSize + 3) : 16
    readonly property int radius: size === "sm" ? Theme.rSm : Theme.rMd
    // Per-variant feel (sheet L1/L2/L3): primary lifts 1 px on hover and presses to 0.97 with a spring release;
    // secondary and inverse press crisply to 0.98; danger presses to 0.97; ghost and muted change colour only.
    readonly property bool lifted: look === "primary" && hot && !down
    readonly property real pressScale: (look === "primary" || look === "danger" || look === "success") ? 0.97
        : (look === "secondary" || look === "inverse" || look === "danger-outline") ? 0.98 : 1

    readonly property color bgRest: look === "primary" ? Theme.primary
        : look === "danger" ? Theme.danger
        : look === "success" ? root.successColor
        : look === "muted" ? Theme.bgSubtle
        : look === "inverse" ? "#E7EBF1"
        : (look === "secondary" || look === "danger-outline") ? Theme.bgSurface : "transparent"
    readonly property color bgHot: look === "primary" ? Theme.primaryHover
        : look === "danger" ? Qt.darker(Theme.danger, 1.1)
        : look === "success" ? Qt.darker(root.successColor, 1.12)
        : look === "muted" ? Theme.borderDefault
        : look === "inverse" ? "#FFFFFF"
        : look === "danger-outline" ? Theme.danger
        : Theme.bgHover
    // Pressed primary goes darker than rest (graphite ink), hover goes lighter.
    readonly property color bgDown: look === "primary" ? "#111827"
        : look === "danger" ? Qt.darker(Theme.danger, 1.25)
        : look === "success" ? Qt.darker(root.successColor, 1.3)
        : look === "muted" ? Theme.borderDefault
        : look === "inverse" ? "#D5DBE4"
        : look === "danger-outline" ? Qt.darker(Theme.danger, 1.18)
        : Theme.bgSubtle
    readonly property color bgColor: down ? bgDown : (hot ? bgHot : bgRest)
    readonly property color borderColor: (look === "secondary" || look === "muted")
        ? ((hot || down) ? Theme.borderStrong : Theme.borderDefault)
        : look === "danger-outline"
            ? (down ? Qt.darker(Theme.danger, 1.25) : hot ? Qt.darker(Theme.danger, 1.12) : Theme.borderDefault)
            : "transparent"
    readonly property color fgColor: look === "inverse" ? Theme.textPrimary
        : look === "danger-outline" ? ((hot || down) ? Theme.textOnPrimary : Theme.textPrimary)
        : solid ? Theme.textOnPrimary
        : look === "muted" ? Theme.textSecondary
        : (look === "ghost" && !(hot || down)) ? Theme.textSecondary : Theme.textPrimary
    readonly property color iconColor: look === "danger-outline" ? ((hot || down) ? Theme.textOnPrimary : Theme.danger) : fgColor

    implicitWidth: row.implicitWidth + 2 * padX
    width: block && parent ? parent.width : implicitWidth
    implicitHeight: controlHeight
    height: controlHeight
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45

    Keys.onSpacePressed: { if (enabled && !loading) root.clicked() }
    Keys.onReturnPressed: { if (enabled && !loading) root.clicked() }
    Keys.onEnterPressed: { if (enabled && !loading) root.clicked() }

    // Everything drawn lives in `face`; the hover lift and the press squeeze move only `face`.
    // HoverHandler and TapHandler stay on the still root: when the item that detects the pointer
    // moves with its own hover, a pointer on the edge row leaves and re-enters it in a loop and
    // the button flickers (docs/agents/QML_INTERACTION_RULES.md, rule 1).
    Item {
        id: face
        anchors.fill: parent
        // Press: quick squeeze; the primary release overshoots on the spring curve. Reduce-motion jumps to the end states.
        scale: root.down ? root.pressScale : 1
        Behavior on scale {
            NumberAnimation {
                duration: Theme.dur(root.look === "primary" && !root.down ? Theme.motion.fast : Theme.motion.instant)
                easing.type: Easing.Bezier
                easing.bezierCurve: root.look === "primary" && !root.down ? Theme.easing.spring : Theme.easing.standard
            }
        }
        // Primary hover lift: 1 px up by transform only, so layout and metrics stay put.
        transform: Translate {
            y: root.lifted ? -1 : 0
            Behavior on y { NumberAnimation { duration: Theme.dur(Theme.motion.fast); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.spring } }
        }

        // Primary hover shadow: two low-opacity offset plates stand in for a blur (no effect layer, no MultiEffect cost).
        Rectangle {
            x: 0
            y: 2
            width: root.width
            height: root.height
            radius: root.radius
            color: Theme.textPrimary
            opacity: root.lifted ? 0.10 : 0
            Behavior on opacity { NumberAnimation { duration: Theme.dur(Theme.motion.fast) } }
        }
        Rectangle {
            x: -2
            y: 3
            width: root.width + 4
            height: root.height + 4
            radius: root.radius + 2
            color: Theme.textPrimary
            opacity: root.lifted ? 0.05 : 0
            Behavior on opacity { NumberAnimation { duration: Theme.dur(Theme.motion.fast) } }
        }

        // Subtle tactile grounding shadow for outlined desktop buttons.
        Rectangle {
            x: 0
            y: 1
            width: root.width
            height: root.height
            radius: root.radius
            color: Theme.textPrimary
            opacity: (!root.down && root.enabled && (root.look === "secondary" || root.look === "danger-outline")) ? 0.05 : 0
            Behavior on opacity { NumberAnimation { duration: Theme.dur(Theme.motion.instant) } }
        }

        // B1 background tint on hover (fast); press uses instant.
        Rectangle {
            id: bg
            anchors.fill: parent
            radius: root.radius
            color: root.bgColor
            border.width: 1
            border.color: root.borderColor
            Behavior on color { ColorAnimation { duration: root.down ? Theme.motion.instant : Theme.motion.fast; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard } }
            Behavior on border.color { ColorAnimation { duration: Theme.motion.fast; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard } }
        }

        // B2 focus ring (keyboard focus only: the item takes focus from Tab, not from the mouse).
        FocusRing {
            target: bg
            shown: root.activeFocus || root.forceFocus
            targetRadius: root.radius
            ringColor: root.look === "inverse" ? "#E7EBF1" : Theme.primary
        }

        Row {
            id: row
            anchors.centerIn: parent
            height: root.controlHeight
            spacing: root.iconSpacing

            Item {
                id: lead
                width: root.iconSize
                height: root.controlHeight
                visible: root.loading || root.icon !== "" || root.blocked

                Icon {
                    anchors.centerIn: parent
                    visible: !root.loading
                    name: root.blocked ? "lock" : root.icon
                    size: root.iconSize
                    color: root.iconColor
                }

                // Spinner (loading replaces the icon). Stops when reduce-motion or the window is minimised.
                Shape {
                    id: spinner
                    anchors.centerIn: parent
                    width: 14
                    height: 14
                    visible: root.loading
                    ShapePath {
                        strokeColor: root.iconColor
                        strokeWidth: 2
                        fillColor: "transparent"
                        capStyle: ShapePath.RoundCap
                        PathAngleArc { centerX: 7; centerY: 7; radiusX: 6; radiusY: 6; startAngle: 0; sweepAngle: 270 }
                    }
                    NumberAnimation on rotation {
                        from: 0
                        to: 360
                        duration: Theme.motion.loopShimmer
                        loops: Animation.Infinite
                        running: spinner.visible && !Theme.reduceMotion && root.windowLive
                    }
                }
            }

            Text {
                visible: root.text !== ""
                height: root.controlHeight
                verticalAlignment: Text.AlignVCenter
                horizontalAlignment: Text.AlignHCenter
                text: root.text
                font.family: Theme.fontFamily
                font.pixelSize: root.labelSize
                font.weight: root.solid ? Theme.weightSemibold : Theme.weightMedium
                color: root.fgColor
                Behavior on color { ColorAnimation { duration: Theme.motion.fast; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard } }
            }
        }
    }

    HoverHandler {
        id: hover
        enabled: root.enabled
    }

    TapHandler {
        id: tap
        enabled: root.enabled && !root.loading
        onTapped: root.clicked()
    }
}
