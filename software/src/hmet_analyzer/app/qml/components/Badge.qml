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
    readonly property bool _statusTone: tone === "success" || tone === "warning" || tone === "danger"
    readonly property color _toneAccent: tone === "success" ? Theme.success
        : tone === "warning" ? Theme.warning
        : tone === "danger" ? Theme.danger
        : (tone === "info" || tone === "primary") ? Theme.primary
        : Theme.textSecondary
    readonly property color fg: fgColor.a > 0 ? fgColor : (tone === "info" || tone === "primary" || _statusTone) ? Theme.textPrimary
        : Theme.textSecondary
    readonly property color iconColor: fgColor.a > 0 ? fgColor : _toneAccent
    readonly property color tint: tintColor.a > 0 ? tintColor : (tone === "info" || tone === "primary") ? Theme.primarySubtle
        : _statusTone ? "#F5F6F8"
        : Theme.bgSubtle
    readonly property color effectiveBorder: borderColor.a > 0 ? borderColor
        : _statusTone ? "#E4E7EC"
        : "transparent"

    implicitWidth: row.implicitWidth + 16
    implicitHeight: 22
    width: implicitWidth
    height: implicitHeight
    radius: height / 2
    color: tint
    border.width: effectiveBorder.a > 0 ? 1 : 0
    border.color: effectiveBorder
    Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

    Row {
        id: row
        anchors.centerIn: parent
        height: root.height
        spacing: 5

        Rectangle {
            width: 6
            height: 6
            radius: 3
            anchors.verticalCenter: parent.verticalCenter
            visible: root._statusTone && root.icon === ""
            color: root.iconColor
        }
        Item {
            width: 12
            height: root.height
            visible: root.icon !== ""
            Icon {
                anchors.centerIn: parent
                name: root.icon
                size: 12
                color: root.iconColor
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
