import QtQuick
import Theme

// StatusDot (sheet .status-dot), size 8. status: none | ready | running | done | attention | error.
// none = hollow ring (borderStrong); ready = primarySubtle fill with a primary inset ring;
// running = primary dot with a halo pulse (D8). Colour changes crossfade (D9, base).
// Status is never colour-only: hover shows a Tooltip with the state name (tooltipText overrides it).
Item {
    id: root

    property string status: "none"
    property int size: 8
    property string tooltipText: ""

    // Gallery hook
    property bool forceHover: false

    readonly property bool windowLive: Window.window ? Window.window.visibility !== Window.Minimized : true
    // D8 halo runs only while running, visible, not reduce-motion and the window is not minimised.
    readonly property bool pulsing: status === "running" && visible && !Theme.reduceMotion && windowLive
    readonly property string label: tooltipText !== "" ? tooltipText : stateLabel(status)

    readonly property color dotColor: status === "done" ? Theme.success
        : status === "attention" ? Theme.warning
        : status === "error" ? Theme.danger
        : status === "running" ? Theme.primary
        : status === "ready" ? Theme.primarySubtle
        : "transparent"
    readonly property color ringColor: status === "none" ? Theme.borderStrong
        : status === "ready" ? Theme.primary
        : "transparent"
    readonly property real ringWidth: (status === "none" || status === "ready") ? 1.5 : 0

    function stateLabel(s) {
        switch (s) {
        case "ready": return qsTr("Ready")
        case "running": return qsTr("Running")
        case "done": return qsTr("Done")
        case "attention": return qsTr("Needs attention")
        case "error": return qsTr("Error")
        default: return qsTr("Idle")
        }
    }

    width: size
    height: size
    implicitWidth: size
    implicitHeight: size

    // D8 halo: scale 1 -> 2.2 and opacity .4 -> 0 over loopPulse, looping.
    Rectangle {
        id: halo
        anchors.centerIn: parent
        width: root.size
        height: root.size
        radius: width / 2
        color: "transparent"
        border.width: 2
        border.color: Theme.primary
        visible: root.pulsing
        ParallelAnimation {
            running: root.pulsing && halo.visible && !Theme.reduceMotion && (!halo.Window.window || halo.Window.window.visibility !== Window.Minimized)
            loops: Animation.Infinite
            NumberAnimation {
                target: halo
                property: "scale"
                from: 1; to: 2.2
                duration: Theme.motion.loopPulse
                easing.type: Easing.OutCubic
            }
            NumberAnimation {
                target: halo
                property: "opacity"
                from: 0.4; to: 0
                duration: Theme.motion.loopPulse
                easing.type: Easing.OutCubic
            }
        }
    }

    // D9 colour crossfade (base)
    Rectangle {
        id: dot
        anchors.fill: parent
        radius: width / 2
        color: root.dotColor
        border.width: root.ringWidth
        border.color: root.ringColor
        Behavior on color { ColorAnimation { duration: Theme.motion.base } }
        Behavior on border.color { ColorAnimation { duration: Theme.motion.base } }
    }

    HoverHandler {
        id: hover
    }

    Tooltip {
        target: root
        text: root.label
        shown: hover.hovered || root.forceHover
    }
}
