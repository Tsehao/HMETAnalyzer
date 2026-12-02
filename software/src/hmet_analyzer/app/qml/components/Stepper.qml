import QtQuick
import Theme

// Number stepper (sheet .stepper): grid 32 | value | 32, height 36 (30 with size "sm"). The value changes instantly (B8 is P3).
// valueModified(real) fires only when the value actually changes.
Rectangle {
    id: root

    property real value: 0
    property real from: 0
    property real to: 100
    property real stepSize: 1
    property int decimals: 0
    property string suffix: ""
    property string size: "md"

    // Gallery hook
    property bool forceFocus: false

    signal valueModified(real value)

    function setValue(v) {
        const clamped = Math.max(root.from, Math.min(root.to, v))
        const rounded = Number(clamped.toFixed(root.decimals))
        if (rounded !== root.value) {
            root.value = rounded
            root.valueModified(rounded)
        }
    }
    function step(dir) {
        setValue(root.value + dir * root.stepSize)
    }

    implicitWidth: 140
    implicitHeight: size === "sm" ? 30 : 36
    width: implicitWidth
    height: implicitHeight
    radius: Theme.rSm
    color: Theme.bgSurface
    border.width: 1
    border.color: Theme.borderDefault
    clip: true
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45

    Keys.onLeftPressed: root.step(-1)
    Keys.onDownPressed: root.step(-1)
    Keys.onRightPressed: root.step(1)
    Keys.onUpPressed: root.step(1)

    // Minus part
    Rectangle {
        id: minus
        x: 0
        y: 0
        width: 32
        height: root.height
        color: minusTap.pressed ? Theme.bgSubtle : (minusHover.hovered ? Theme.bgHover : "transparent")
        Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

        HoverHandler {
            id: minusHover
            enabled: root.enabled && root.value > root.from
        }
        TapHandler {
            id: minusTap
            enabled: root.enabled && root.value > root.from
            onTapped: root.step(-1)
        }
        Icon {
            anchors.centerIn: parent
            name: "minus"
            size: 16
            color: root.value > root.from ? Theme.textSecondary : Theme.textMuted
        }
    }

    // Value part, framed by 1 px lines on both sides.
    Item {
        id: centre
        x: 32
        y: 0
        width: root.width - 64
        height: root.height

        Rectangle {
            x: 0
            y: 0
            width: 1
            height: parent.height
            color: Theme.borderDefault
        }
        Rectangle {
            x: parent.width - 1
            y: 0
            width: 1
            height: parent.height
            color: Theme.borderDefault
        }
        Text {
            anchors.centerIn: parent
            text: root.value.toFixed(root.decimals) + root.suffix
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
            font.features: ({ "tnum": 1 })
            color: Theme.textPrimary
        }
    }

    // Plus part
    Rectangle {
        id: plus
        x: root.width - 32
        y: 0
        width: 32
        height: root.height
        color: plusTap.pressed ? Theme.bgSubtle : (plusHover.hovered ? Theme.bgHover : "transparent")
        Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

        HoverHandler {
            id: plusHover
            enabled: root.enabled && root.value < root.to
        }
        TapHandler {
            id: plusTap
            enabled: root.enabled && root.value < root.to
            onTapped: root.step(1)
        }
        Icon {
            anchors.centerIn: parent
            name: "plus"
            size: 16
            color: root.value < root.to ? Theme.textSecondary : Theme.textMuted
        }
    }

    FocusRing {
        target: root
        shown: root.activeFocus || root.forceFocus
        targetRadius: Theme.rSm
    }
}
