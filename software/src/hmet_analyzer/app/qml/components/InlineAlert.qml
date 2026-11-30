import QtQuick
import Theme

// Inline alert / banner (sheet .alert and .banner). Subtle tone background, tone icon, radius rMd.
//   InlineAlert { tone: "warning"; title: "Results are stale."; text: "AOI changed after this run."
//                 actionText: "Re-run"; onActionTriggered: ... }
// tone: "info" | "warning" | "danger" | "success"
Rectangle {
    id: root

    property string tone: "info"
    property string title: ""
    property string text: ""
    property string actionText: ""
    signal actionTriggered()

    readonly property color toneColor: tone === "warning" ? Theme.warning
                                       : tone === "danger" ? Theme.danger
                                       : tone === "success" ? Theme.success
                                       : Theme.primary
    readonly property color toneSubtle: tone === "warning" ? Theme.warningSubtle
                                        : tone === "danger" ? Theme.dangerSubtle
                                        : tone === "success" ? Theme.successSubtle
                                        : Theme.primarySubtle
    readonly property string toneIcon: tone === "warning" ? "alert"
                                       : tone === "danger" ? "alert"
                                       : tone === "success" ? "check-circle"
                                       : "info"

    implicitWidth: 420
    height: Math.max(textCol.height, actionBtn.visible ? actionBtn.height : 0) + 20
    radius: Theme.rMd
    color: toneSubtle
    border.width: 1
    border.color: Qt.alpha(toneColor, 0.35)

    Icon {
        id: ic
        x: 12
        y: 10
        name: root.toneIcon
        color: root.toneColor
        size: 18
    }

    Column {
        id: textCol
        x: 40
        y: 10
        width: root.width - 40 - (actionBtn.visible ? actionBtn.width + 24 : 12)
        spacing: 2

        Text {
            width: parent.width
            visible: text !== ""
            text: root.title
            wrapMode: Text.WordWrap
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsControl
            font.weight: Theme.weightSemibold
            lineHeight: Theme.lhTight
            color: Theme.textPrimary
        }
        Text {
            width: parent.width
            visible: text !== ""
            text: root.text
            wrapMode: Text.WordWrap
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsHelper
            lineHeight: Theme.lhNormal
            color: Theme.textSecondary
        }
    }

    Button {
        id: actionBtn
        visible: root.actionText !== ""
        x: root.width - width - 12
        y: (root.height - height) / 2
        text: root.actionText
        size: "sm"
        variant: "secondary"
        onClicked: root.actionTriggered()
    }
}
