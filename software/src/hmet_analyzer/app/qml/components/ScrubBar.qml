import QtQuick
import Theme

// Seek bar: 4 px track, 12 px knob, primary fill (mockup .scrub).
// The parent owns `value` (0..1). Position is never animated here (C3): the
// playback clock drives it per frame. Click and drag emit `seekRequested`.
Item {
    id: root
    property real value: 0          // playhead position 0..1
    property real buffered: -1      // optional buffered end 0..1, -1 = none
    property bool forceHover: false // gallery: show the hover state

    readonly property bool hovered: area.containsMouse || forceHover
    readonly property bool scrubbing: area.pressed
    readonly property bool active: hovered || scrubbing
    readonly property real inset: 8 // half of the largest knob (16 px)
    readonly property real trackLength: Math.max(0, root.width - 2 * root.inset)

    signal seekRequested(real pos)

    implicitWidth: 160
    implicitHeight: 16
    opacity: enabled ? 1 : 0.45

    function clamp01(v) { return Math.max(0, Math.min(1, v)) }

    // Track (C2: 4 px -> 6 px while hovered or dragged).
    Rectangle {
        id: track
        x: root.inset
        width: root.trackLength
        anchors.verticalCenter: parent.verticalCenter
        height: root.active ? 6 : 4
        radius: height / 2
        color: Theme.bgSubtle
        Behavior on height {
            NumberAnimation { duration: Theme.dur(Theme.motion.fast); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.spring } // C2 track thicken (spring; instant under reduce-motion)
        }

        Rectangle {
            visible: root.buffered >= 0
            x: 0
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width * root.clamp01(root.buffered)
            height: parent.height
            radius: height / 2
            color: Theme.primaryBorder
        }

        Rectangle {
            id: fill
            x: 0
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width * root.clamp01(root.value)
            height: parent.height
            radius: height / 2
            color: Theme.primary
        }
    }

    // Faint graphite halo around the knob while dragging (a 4 px ring at 14 %, drawn under the knob).
    Rectangle {
        id: halo
        anchors.centerIn: knob
        width: knob.width + 8
        height: width
        radius: width / 2
        color: Theme.primary
        opacity: root.scrubbing ? 0.14 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.dur(Theme.motion.fast) } }
    }

    // Knob (C2: 12 px -> 16 px while hovered or dragged).
    Rectangle {
        id: knob
        width: root.active ? 16 : 12
        height: width
        radius: width / 2
        anchors.verticalCenter: parent.verticalCenter
        x: root.inset + root.trackLength * root.clamp01(root.value) - width / 2
        color: Theme.bgSurface
        border.width: 2
        border.color: Theme.primary
        Behavior on width {
            NumberAnimation { duration: Theme.dur(Theme.motion.fast); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.spring } // C2 knob grow (spring; instant under reduce-motion)
        }
    }

    MouseArea {
        id: area
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        preventStealing: true

        function seekTo(mx) {
            if (root.trackLength <= 0)
                return
            root.seekRequested(root.clamp01((mx - root.inset) / root.trackLength))
        }
        onPressed: (mouse) => seekTo(mouse.x)
        onPositionChanged: (mouse) => { if (pressed) seekTo(mouse.x) }
    }
}
