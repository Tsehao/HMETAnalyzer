import QtQuick
import Theme

// Row-level delete with a two-step inline confirmation (motion checklist 3.1, method 2).
// Resting: a quiet 28 x 28 trash icon. The first click opens the control in place into a red
// "Confirm remove" pill with a cancel x on its left. The second click emits confirmed(); the
// caller runs its action from that handler and the control closes again. An armed control
// closes by itself after 3 s without a second click. Nothing waits on the animation:
// confirmed() is emitted from the click itself.
Item {
    id: root

    property string icon: "trash"
    property string tooltip: ""
    property bool armed: false
    property bool tipShown: false

    signal confirmed()

    function disarm() {
        armed = false
        idleTimer.stop()
    }

    function activate() {
        if (!enabled)
            return
        if (!armed) {
            armed = true
            idleTimer.restart()
            return
        }
        disarm()
        confirmed()
    }

    // Armed width = cancel slot (24 px x + 4 px gap) + pill (label plus 12 px padding per side).
    property real _cancelSlot: armed ? 28 : 0
    property real _pillWidth: armed ? confirmLabel.implicitWidth + 2 * Theme.sp3 : 28
    Behavior on _cancelSlot {
        NumberAnimation { duration: Theme.dur(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.spring }
    }
    Behavior on _pillWidth {
        NumberAnimation { duration: Theme.dur(Theme.motion.base); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.spring }
    }

    implicitWidth: _cancelSlot + _pillWidth
    implicitHeight: 28
    width: implicitWidth
    height: implicitHeight
    opacity: enabled ? 1 : 0.45
    activeFocusOnTab: true

    onEnabledChanged: if (!enabled) disarm()
    onVisibleChanged: if (!visible) disarm()
    // However the control gets armed, it closes on its own after 3 s without a second click.
    onArmedChanged: armed ? idleTimer.restart() : idleTimer.stop()

    Keys.onSpacePressed: root.activate()
    Keys.onReturnPressed: root.activate()
    Keys.onEnterPressed: root.activate()
    Keys.onEscapePressed: (event) => {
        if (root.armed)
            root.disarm()
        else
            event.accepted = false
    }

    HoverHandler {
        id: hover
        enabled: root.enabled
        onHoveredChanged: {
            root.tipShown = false
            if (hovered && root.tooltip !== "")
                tipTimer.restart()
            else
                tipTimer.stop()
        }
    }

    Timer {
        id: tipTimer
        interval: 500
        onTriggered: root.tipShown = true
    }

    Timer {
        id: idleTimer
        interval: 3000
        onTriggered: root.disarm()
    }

    // Cancel x, left of the pill, only while armed.
    Item {
        id: cancelBtn
        x: 0
        y: (root.height - height) / 2
        width: 24
        height: 24
        enabled: root.armed
        opacity: root.armed ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: Theme.fade(Theme.motion.fast) } }

        Rectangle {
            anchors.fill: parent
            radius: Theme.rSm
            color: cancelTap.pressed ? Theme.bgSubtle : (cancelHover.hovered ? Theme.bgHover : "transparent")
        }

        Icon {
            anchors.centerIn: parent
            name: "x"
            size: 12
            color: cancelHover.hovered ? Theme.textPrimary : Theme.textSecondary
        }

        HoverHandler { id: cancelHover }

        TapHandler {
            id: cancelTap
            onTapped: root.disarm()
        }

        Accessible.role: Accessible.Button
        Accessible.name: qsTr("Cancel")
    }

    // Pill: trash icon at rest, "Confirm remove" once armed.
    Rectangle {
        id: pill
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        width: root._pillWidth
        height: 28
        radius: Theme.rSm
        color: root.armed ? Theme.danger
            : (pillTap.pressed ? Theme.bgSubtle : (hover.hovered ? Theme.bgHover : "transparent"))
        Behavior on color { ColorAnimation { duration: Theme.dur(Theme.motion.fast) } }

        Icon {
            anchors.centerIn: parent
            name: root.icon
            size: 16
            color: hover.hovered ? Theme.danger : Theme.textSecondary
            opacity: root.armed ? 0 : 1
            Behavior on opacity { NumberAnimation { duration: Theme.fade(Theme.motion.fast) } }
        }

        Text {
            id: confirmLabel
            anchors.centerIn: parent
            text: qsTr("Confirm remove")
            color: Theme.textOnPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
            font.weight: Font.DemiBold
            opacity: root.armed ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: Theme.fade(Theme.motion.fast) } }
        }

        TapHandler {
            id: pillTap
            enabled: root.enabled
            onTapped: root.activate()
        }

        Accessible.role: Accessible.Button
        Accessible.name: root.armed ? confirmLabel.text : root.tooltip
    }

    Tooltip {
        target: root
        text: root.tooltip
        shown: root.tipShown && root.tooltip !== "" && !root.armed
    }

    FocusRing {
        target: root
        shown: root.activeFocus
        targetRadius: Theme.rSm
    }
}
