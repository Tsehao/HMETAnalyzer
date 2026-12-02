import QtQuick
import Theme

// Read-outs for a page header: a small label over a value, cells split by hairlines,
// on one subtle pill so they read as one group between the tabs and the buttons.
// Label and value are centred in their cell.
// items: [{ label, value, tone? }]; tone: "primary" | "success" | "warning" | "" (plain).
Rectangle {
    id: root

    property var items: []

    function toneColor(tone) {
        return tone === "primary" ? Theme.primary
            : tone === "success" ? Theme.success
            : tone === "warning" ? Theme.warning
            : Theme.textPrimary
    }

    implicitWidth: row.implicitWidth
    implicitHeight: 40
    width: implicitWidth
    height: implicitHeight
    radius: Theme.rMd
    color: Theme.bgSubtle
    border.width: 1
    border.color: Theme.borderDefault

    Row {
        id: row
        height: parent.height

        Repeater {
            model: root.items
            delegate: Row {
                id: cell
                required property var modelData
                required property int index
                height: row.height

                Rectangle {
                    visible: cell.index > 0
                    width: 1
                    height: parent.height - 16
                    anchors.verticalCenter: parent.verticalCenter
                    color: Theme.borderDefault
                }
                Column {
                    anchors.verticalCenter: parent.verticalCenter
                    leftPadding: Theme.sp4
                    rightPadding: Theme.sp4
                    spacing: 1
                    Text {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: cell.modelData.label
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsMicro
                        font.weight: Theme.weightSemibold
                        font.capitalization: Theme.groupCapitalization
                    }
                    Text {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: String(cell.modelData.value)
                        color: root.toneColor(cell.modelData.tone || "")
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Theme.weightSemibold
                        font.features: { "tnum": 1 }
                    }
                }
            }
        }
    }
}
