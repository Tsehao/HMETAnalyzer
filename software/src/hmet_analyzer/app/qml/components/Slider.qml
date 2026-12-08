import QtQuick
import Theme

// Slider (sheet .slider): 4 px track (bgSubtle), primary fill, 14 px white knob with 2 px primary border.
// Knob grows to 16 px on hover or drag (fast). Keyboard: arrows step by stepSize.
Item {
    id: root

    property real value: 0
    property real from: 0
    property real to: 100
    property real stepSize: 1

    // Gallery hook
    property bool forceHover: false

    readonly property real frac: to > from ? Math.max(0, Math.min(1, (value - from) / (to - from))) : 0
    readonly property bool active: enabled && (mouse.containsMouse || mouse.pressed || forceHover)

    signal moved(real value)

    function setFraction(f) {
        const raw = root.from + Math.max(0, Math.min(1, f)) * (root.to - root.from)
        let v = root.stepSize > 0 ? root.from + Math.round((raw - root.from) / root.stepSize) * root.stepSize : raw
        v = Math.max(root.from, Math.min(root.to, v))
        if (v !== root.value) {
            root.value = v
            root.moved(v)
        }
    }
    function nudge(d) {
        if (root.to > root.from)
            setFraction(root.frac + d * root.stepSize / (root.to - root.from))
    }

    implicitWidth: 200
    implicitHeight: 20
    width: implicitWidth
    height: implicitHeight
    activeFocusOnTab: true

    Keys.onLeftPressed: root.nudge(-1)
    Keys.onDownPressed: root.nudge(-1)
    Keys.onRightPressed: root.nudge(1)
    Keys.onUpPressed: root.nudge(1)

    Rectangle {
        id: track
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        height: 4
        radius: height / 2
        color: Theme.bgSubtle
    }

    Rectangle {
        id: fill
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        width: root.frac * root.width
        height: 4
        radius: height / 2
        color: root.enabled ? Theme.primary : Theme.textDisabled
    }

    Rectangle {
        id: knob
        // B-knob hover/drag size change (fast)
        width: root.active ? 16 : 14
        height: width
        radius: width / 2
        anchors.verticalCenter: parent.verticalCenter
        x: root.frac * root.width - width / 2
        color: Theme.bgSurface
        border.width: 2
        border.color: root.enabled ? Theme.primary : Theme.textDisabled
        Behavior on width { NumberAnimation { duration: Theme.motion.fast; easing.type: Easing.OutCubic } }
    }

    FocusRing {
        target: knob
        shown: root.activeFocus
        targetRadius: knob.width / 2
    }

    MouseArea {
        id: mouse
        anchors.fill: parent
        enabled: root.enabled
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onPressed: (m) => {
            root.forceActiveFocus()
            root.setFraction(m.x / width)
        }
        onPositionChanged: (m) => {
            if (pressed)
                root.setFraction(m.x / width)
        }
    }
}
