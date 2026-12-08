import QtQuick
import Theme

// KPI card (mockup .kpi). Value uses fsKpi tabular figures; delta shows an arrow for up/down
// (minus for neutral). loading shows grey placeholder blocks instead of the value.
Rectangle {
    id: root

    property string label: ""
    property string value: ""
    property string unit: ""
    property string delta: ""
    property string deltaTone: "neutral"    // up | down | neutral
    property string icon: ""                // Icon name, optional
    property string iconTone: "primary"     // primary | success | warning | neutral
    property bool loading: false

    readonly property color _iconBg: iconTone === "success" ? Theme.successSubtle
                                    : iconTone === "warning" ? Theme.warningSubtle
                                    : iconTone === "neutral" ? Theme.bgSubtle
                                    : Theme.primarySubtle
    readonly property color _iconFg: iconTone === "success" ? Theme.success
                                    : iconTone === "warning" ? Theme.warning
                                    : iconTone === "neutral" ? Theme.textSecondary
                                    : Theme.primary
    readonly property color _deltaFg: deltaTone === "up" ? Theme.success
                                     : deltaTone === "down" ? Theme.danger
                                     : Theme.textMuted

    implicitWidth: 220
    implicitHeight: content.implicitHeight + 2 * Theme.sp4
    radius: Theme.rLg
    color: Theme.bgSurface
    border.width: 1
    border.color: Theme.borderDefault

    Column {
        id: content
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: Theme.sp4
        spacing: 6

        // Header: optional icon box, then the label.
        Item {
            width: parent.width
            height: 32

            Rectangle {
                id: iconBox
                visible: root.icon !== ""
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                width: 32
                height: 32
                radius: Theme.rMd
                color: root._iconBg

                Icon {
                    anchors.centerIn: parent
                    name: root.icon
                    size: 16
                    color: root._iconFg
                }
            }

            Text {
                anchors.left: parent.left
                anchors.leftMargin: root.icon !== "" ? 40 : 0
                anchors.verticalCenter: parent.verticalCenter
                text: root.label
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsControl
                font.weight: Theme.weightMedium
            }
        }

        // Value (hidden while loading).
        Item {
            width: parent.width
            height: valueText.implicitHeight
            visible: !root.loading

            Text {
                id: valueText
                anchors.left: parent.left
                anchors.top: parent.top
                text: root.value
                color: Theme.textPrimary
                font.family: Theme.fontDisplay
                font.pixelSize: Theme.fsKpi
                font.weight: Theme.weightBold
                font.letterSpacing: -0.5
                font.features: { "tnum": 1 }
            }
            Text {
                visible: root.unit !== ""
                anchors.left: valueText.right
                anchors.leftMargin: Theme.sp2
                anchors.baseline: valueText.baseline
                text: root.unit
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
                font.weight: Theme.weightSemibold
            }
        }

        // Loading placeholder: grey blocks.
        Column {
            visible: root.loading
            width: parent.width
            spacing: 10
            topPadding: 6

            Rectangle {
                width: parent.width * 0.55
                height: 32
                radius: Theme.rSm
                color: Theme.bgSubtle
            }
            Rectangle {
                width: parent.width * 0.8
                height: 12
                radius: Theme.rSm
                color: Theme.bgSubtle
            }
        }

        // Delta line.
        Item {
            width: parent.width
            height: 16
            visible: !root.loading && root.delta !== ""

            Icon {
                id: deltaIcon
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                name: root.deltaTone === "up" ? "chev-up"
                      : root.deltaTone === "down" ? "chev-down" : "minus"
                size: 14
                color: root._deltaFg
            }
            Text {
                anchors.left: deltaIcon.right
                anchors.leftMargin: 6
                anchors.verticalCenter: parent.verticalCenter
                text: root.delta
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
                font.weight: Font.DemiBold
                font.features: { "tnum": 1 }
            }
        }
    }
}
