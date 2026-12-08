import QtQuick
import QtQuick.Layouts
import Theme

// Speech-bubble card for spotlight hints.
// mode "tour":  stage chip, title, body, [Previous] n / N [Next | Done]; "Don't show again"
//               appears on the last step.
// mode "guard": title, body, optional action button and "Got it".
Item {
    id: root

    property string mode: "tour"
    property string stageLabel: ""
    property string title: ""
    property string body: ""
    property int stepIndex: 0
    property int stepCount: 1
    property bool isFirst: true
    property bool isLast: true
    property string actionLabel: ""
    property alias dontShowAgain: dontShow.checked

    signal previousRequested()
    signal nextRequested()
    signal finishRequested(bool dontShowAgain)
    signal dismissRequested()
    signal actionRequested()

    width: 328
    height: card.height

    // Vector layered shadow (MultiEffect shows FBO colour artifacts inside QQuickWidget).
    Rectangle {
        x: -4; y: 4; width: card.width + 8; height: card.height + 10
        radius: Theme.rLg + 4
        color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.04)
    }
    Rectangle {
        x: -2; y: 2; width: card.width + 4; height: card.height + 6
        radius: Theme.rLg + 2
        color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.06)
    }

    Rectangle {
        id: card
        width: root.width
        height: content.implicitHeight + 2 * Theme.sp4
        radius: Theme.rLg
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.primaryBorder

        // Swallow clicks so they never reach the dim layer underneath.
        MouseArea { anchors.fill: parent; acceptedButtons: Qt.AllButtons }

        ColumnLayout {
            id: content
            x: Theme.sp4
            y: Theme.sp4
            width: parent.width - 2 * Theme.sp4
            spacing: Theme.sp2

            Rectangle {
                visible: root.mode === "tour" && root.stageLabel !== ""
                Layout.preferredHeight: 22
                Layout.preferredWidth: stageText.implicitWidth + 2 * Theme.sp2
                Layout.maximumWidth: content.width
                radius: height / 2
                color: Theme.primarySubtle
                Text {
                    id: stageText
                    anchors.fill: parent
                    anchors.leftMargin: Theme.sp2
                    anchors.rightMargin: Theme.sp2
                    verticalAlignment: Text.AlignVCenter
                    text: root.stageLabel
                    elide: Text.ElideRight
                    color: Theme.primary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsMicro
                    font.weight: Theme.weightSemibold
                }
            }

            Text {
                Layout.fillWidth: true
                text: root.title
                wrapMode: Text.WordWrap
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsSection
                font.weight: Theme.weightSemibold
                lineHeight: Theme.lhTight
            }

            Text {
                Layout.fillWidth: true
                text: root.body
                wrapMode: Text.WordWrap
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsHelper
                lineHeight: Theme.lhNormal
            }

            Item { Layout.preferredHeight: Theme.sp1 }

            // Tour footer: [Previous]  n / N  [Next | Done]
            RowLayout {
                visible: root.mode === "tour"
                Layout.fillWidth: true
                spacing: Theme.sp2

                Button {
                    text: qsTr("Previous")
                    variant: "secondary"
                    size: "sm"
                    enabled: !root.isFirst
                    onClicked: root.previousRequested()
                }
                Text {
                    Layout.fillWidth: true
                    horizontalAlignment: Text.AlignHCenter
                    text: (root.stepIndex + 1) + " / " + root.stepCount
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    font.weight: Theme.weightMedium
                    font.features: { "tnum": 1 }
                }
                Button {
                    text: root.isLast ? qsTr("Done") : qsTr("Next")
                    variant: "primary"
                    size: "sm"
                    onClicked: root.isLast ? root.finishRequested(dontShow.checked) : root.nextRequested()
                }
            }

            Rectangle {
                visible: root.mode === "tour" && root.isLast
                Layout.fillWidth: true
                Layout.preferredHeight: 1
                color: Theme.borderDefault
            }

            Checkbox {
                id: dontShow
                visible: root.mode === "tour" && root.isLast
                text: qsTr("Don't show again on this page")
            }

            // Guard footer: optional action + Got it
            RowLayout {
                visible: root.mode === "guard"
                Layout.fillWidth: true
                spacing: Theme.sp2
                Item { Layout.fillWidth: true }
                Button {
                    visible: root.actionLabel !== ""
                    text: root.actionLabel
                    variant: "secondary"
                    size: "sm"
                    onClicked: root.actionRequested()
                }
                Button {
                    text: qsTr("Got it")
                    variant: root.actionLabel !== "" ? "primary" : "secondary"
                    size: "sm"
                    onClicked: root.dismissRequested()
                }
            }
        }
    }
}
