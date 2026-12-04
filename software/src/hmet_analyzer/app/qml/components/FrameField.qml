import QtQuick
import Theme

// Frame number field for interval boundaries: stacked + / − on the left, a typed
// value in the middle (Enter or leaving the field applies it; Esc restores it) and a
// "current frame" button on the right that takes the paused video frame.
// Holding + or − repeats. valueModified(int) fires only when the value changes.
Rectangle {
    id: root

    property int value: 0
    property int from: 0
    property int to: 0
    property int currentFrame: -1
    property string size: "sm"
    property string currentText: qsTr("Current")
    property string currentTooltip: qsTr("Set to the current video frame (%1)").arg(root.currentFrame)

    signal valueModified(int value)

    readonly property int stepWidth: 22
    readonly property bool showCurrentText: root.width >= 128
    readonly property real currentWidth: showCurrentText ? currentRow.implicitWidth + 12 : 30

    function setValue(v) {
        if (isNaN(v))
            return
        const clamped = Math.max(root.from, Math.min(root.to, Math.round(v)))
        if (clamped !== root.value)
            root.valueModified(clamped)
        // The page may refuse or clamp; show whatever it holds now.
        field.text = String(root.value)
    }
    function step(dir) {
        setValue(root.value + dir)
    }
    function commitText() {
        const t = field.text.trim()
        if (t === "") {
            field.text = String(root.value)
            return
        }
        setValue(parseInt(t, 10))
    }

    implicitWidth: 180
    implicitHeight: size === "sm" ? 30 : 36
    radius: Theme.rSm
    color: Theme.bgSurface
    border.width: 1
    border.color: field.activeFocus ? Theme.primary : Theme.borderDefault
    opacity: enabled ? 1 : 0.45

    onValueChanged: if (!field.activeFocus) field.text = String(root.value)

    // Stacked + (top) and − (bottom)
    Column {
        id: steps
        x: 0
        y: 0
        width: root.stepWidth
        height: root.height

        Repeater {
            model: [1, -1]
            delegate: Rectangle {
                id: stepCell
                required property int modelData
                readonly property bool can: modelData > 0 ? root.value < root.to : root.value > root.from
                width: steps.width
                height: steps.height / 2
                color: tap.pressed ? Theme.bgSubtle : (hover.hovered ? Theme.bgHover : "transparent")
                Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

                Rectangle {
                    visible: stepCell.modelData > 0
                    anchors.bottom: parent.bottom
                    width: parent.width
                    height: 1
                    color: Theme.borderDefault
                }
                HoverHandler {
                    id: hover
                    enabled: root.enabled && stepCell.can
                }
                TapHandler {
                    id: tap
                    enabled: root.enabled && stepCell.can
                    onPressedChanged: {
                        if (pressed) {
                            field.focus = false
                            root.step(stepCell.modelData)
                            repeat.interval = 400
                            repeat.start()
                        } else {
                            repeat.stop()
                        }
                    }
                }
                Timer {
                    id: repeat
                    repeat: true
                    onTriggered: {
                        interval = 60
                        if (stepCell.can)
                            root.step(stepCell.modelData)
                        else
                            stop()
                    }
                }
                Icon {
                    anchors.centerIn: parent
                    name: stepCell.modelData > 0 ? "plus" : "minus"
                    size: 11
                    color: stepCell.can ? Theme.textSecondary : Theme.textMuted
                }
            }
        }
    }
    Rectangle {
        x: root.stepWidth
        width: 1
        height: root.height
        color: Theme.borderDefault
    }

    // Typed value
    TextInput {
        id: field
        x: root.stepWidth + 1
        width: root.width - root.stepWidth - 2 - root.currentWidth
        height: root.height
        horizontalAlignment: TextInput.AlignHCenter
        verticalAlignment: TextInput.AlignVCenter
        text: String(root.value)
        validator: IntValidator { bottom: 0 }
        selectByMouse: true
        clip: true
        color: Theme.textPrimary
        selectionColor: Theme.primaryBorder
        selectedTextColor: Theme.textPrimary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsLabel
        font.weight: Font.DemiBold
        font.features: ({ "tnum": 1 })
        onEditingFinished: root.commitText()
        onActiveFocusChanged: if (activeFocus) selectAll()
        Keys.onUpPressed: root.step(1)
        Keys.onDownPressed: root.step(-1)
        Keys.onEscapePressed: {
            text = String(root.value)
            focus = false
        }
    }

    Rectangle {
        x: root.width - root.currentWidth - 1
        width: 1
        height: root.height
        color: Theme.borderDefault
    }

    // Current-frame button
    Rectangle {
        id: currentButton
        readonly property bool can: root.enabled && root.currentFrame >= 0
        x: root.width - root.currentWidth
        width: root.currentWidth
        height: root.height
        color: currentTap.pressed ? Theme.bgSubtle : (currentHover.hovered ? Theme.bgHover : "transparent")
        Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

        HoverHandler {
            id: currentHover
            enabled: currentButton.can
        }
        TapHandler {
            id: currentTap
            enabled: currentButton.can
            onTapped: {
                field.focus = false
                root.setValue(root.currentFrame)
            }
        }
        Row {
            id: currentRow
            anchors.centerIn: parent
            spacing: 4
            Icon {
                anchors.verticalCenter: parent.verticalCenter
                name: "target"
                size: 13
                color: currentButton.can ? Theme.textSecondary : Theme.textMuted
            }
            Text {
                visible: root.showCurrentText
                anchors.verticalCenter: parent.verticalCenter
                text: root.currentText
                color: currentButton.can ? Theme.textSecondary : Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: 11
                font.weight: Font.DemiBold
            }
        }
    }

    Tooltip {
        target: currentButton
        text: root.currentTooltip
        shown: currentHover.hovered
    }
}
