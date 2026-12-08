import QtQuick
import Theme

// Read-outs for a page header, one style on every workbench page (AOI, Events, Epoch).
// Each cell: a small muted label over a larger tabular value, left-aligned, with hairlines
// between cells and no fill, so the group sits quietly between the title and the buttons.
// A toned cell gets a dot before its label and the value in the tone colour; a value that
// changes pulses once, so a new count is noticed without a flashing badge.
// items: [{ label, value, tone? }]; tone: "primary" | "success" | "warning" | "danger" | "" (plain).
Item {
    id: root

    property var items: []

    function toneColor(tone) {
        return tone === "primary" ? Theme.primary
            : tone === "success" ? Theme.success
            : tone === "warning" ? Theme.warning
            : tone === "danger" ? Theme.danger
            : Theme.textPrimary
    }

    implicitWidth: row.implicitWidth
    implicitHeight: 38
    width: implicitWidth
    height: implicitHeight

    Row {
        id: row
        height: parent.height

        Repeater {
            model: root.items
            delegate: Row {
                id: cell
                required property var modelData
                required property int index
                readonly property string tone: modelData.tone || ""
                readonly property string valueText: String(modelData.value)
                height: row.height

                Rectangle {
                    visible: cell.index > 0
                    width: 1
                    height: 24
                    anchors.verticalCenter: parent.verticalCenter
                    color: Theme.borderDefault
                }
                Column {
                    anchors.verticalCenter: parent.verticalCenter
                    leftPadding: cell.index > 0 ? Theme.sp3 : 0
                    rightPadding: Theme.sp3
                    spacing: 2

                    Row {
                        spacing: 5
                        Rectangle {
                            visible: cell.tone !== ""
                            width: 6
                            height: 6
                            radius: height / 2
                            anchors.verticalCenter: parent.verticalCenter
                            color: root.toneColor(cell.tone)
                        }
                        Text {
                            text: cell.modelData.label
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsMicro
                            font.weight: Theme.weightSemibold
                            font.capitalization: Theme.groupCapitalization
                            font.letterSpacing: 0.4
                        }
                    }
                    Text {
                        id: valueLabel
                        text: cell.valueText
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsBody + 1
                        font.weight: Theme.weightSemibold
                        font.features: { "tnum": 1 }
                        transformOrigin: Item.Left

                        SequentialAnimation {
                            id: pulse
                            NumberAnimation { target: valueLabel; property: "scale"; to: 1.12; duration: Theme.dur(Theme.motion.fast); easing.type: Easing.OutCubic }
                            NumberAnimation { target: valueLabel; property: "scale"; to: 1; duration: Theme.dur(Theme.motion.base); easing.type: Easing.OutBack }
                        }
                    }
                }

                property bool _ready: false
                Component.onCompleted: _ready = true
                onValueTextChanged: if (_ready && !Theme.reduceMotion) pulse.restart()
            }
        }
    }
}
