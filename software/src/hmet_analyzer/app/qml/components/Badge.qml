import QtQuick
import Theme

// Badge (sheet .badge): 22 px pill, 11 px DemiBold. tone: neutral | info | success | warning | danger.
Rectangle {
    id: root

    property string tone: "neutral"
    property string text: ""
    property string icon: ""
    property color borderColor: "transparent"

    // Opt-in local palette: set fgColor / tintColor / borderColor (transparent = use the tone).
    property color fgColor: "transparent"
    property color tintColor: "transparent"
    readonly property color fg: fgColor.a > 0 ? fgColor : tone === "info" ? Theme.primary
        : tone === "success" ? Theme.success
        : tone === "warning" ? Theme.warning
        : tone === "danger" ? Theme.danger
        : Theme.textSecondary
    readonly property color tint: tintColor.a > 0 ? tintColor : tone === "info" ? Theme.primarySubtle
        : tone === "success" ? Theme.successSubtle
        : tone === "warning" ? Theme.warningSubtle
        : tone === "danger" ? Theme.dangerSubtle
        : Theme.bgSubtle

    implicitWidth: row.implicitWidth + 16
    implicitHeight: 22
    width: implicitWidth
    height: implicitHeight
    radius: 11
    color: tint
    border.width: borderColor.a > 0 ? 1 : 0
    border.color: borderColor
    Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

    Row {
        id: row
        anchors.centerIn: parent
        height: root.height
        spacing: 5

        Item {
            width: 12
            height: root.height
            visible: root.icon !== ""
            Icon {
                anchors.centerIn: parent
                name: root.icon
                size: 12
                color: root.fg
            }
        }
        Text {
            height: root.height
            verticalAlignment: Text.AlignVCenter
            text: root.text
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsMicro
            font.weight: Theme.weightSemibold
            color: root.fg
            Behavior on color { ColorAnimation { duration: Theme.motion.fast } }
        }
    }
}
