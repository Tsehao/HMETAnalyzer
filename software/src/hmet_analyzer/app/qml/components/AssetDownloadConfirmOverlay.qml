import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import Theme

// Fixed-size in-page informed-consent overlay with top-left title, middle
// independently-scrollable agreement box, and pinned bottom action footer.
Rectangle {
    id: root

    property bool shown: false
    property string title: ""
    property string sourceUrl: ""
    property string upstreamUrl: ""
    property string sizeText: ""
    property string destinationPath: ""
    property string licenseBadge: ""
    property string agreementText: ""
    property bool requireConsentCheckbox: false
    property string consentCheckboxText: ""
    property string disagreeText: qsTr("I disagree")
    property string agreeText: qsTr("I agree")
    property string changeFolderText: qsTr("Change folder…")

    signal declined()
    signal agreed()
    signal changeFolderRequested()
    signal openUrlRequested(string url)

    visible: shown
    anchors.fill: parent
    color: "#590F172A"
    z: 40
    focus: shown

    onShownChanged: {
        if (shown) {
            consentBox.checked = false
            agreementFlick.contentY = 0
            forceActiveFocus()
        }
    }

    Keys.onEscapePressed: root.declined()

    MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.AllButtons
        onClicked: root.declined()
    }

    Rectangle {
        id: dialogCard
        objectName: "assetConsentCard"
        anchors.centerIn: parent
        width: Math.min(580, Math.max(360, parent.width - 64))
        height: Math.min(460, Math.max(320, parent.height - 64))
        radius: Theme.rLg
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.borderDefault
        clip: true

        // Absorb clicks on the card so clicking inside does not trigger backdrop decline.
        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.AllButtons
            onClicked: {}
        }

        ColumnLayout {
            anchors.fill: parent
            spacing: 0

            // 1. Pinned top-left title
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 52

                Text {
                    objectName: "assetConsentTitle"
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.leftMargin: 20
                    anchors.rightMargin: 20
                    text: root.title
                    elide: Text.ElideRight
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsSection
                    font.weight: Theme.weightSemibold
                    color: Theme.textPrimary
                }
            }

            // 2. Inset independently-scrollable protocol box (takes majority of modal height)
            Rectangle {
                objectName: "assetConsentInsetBox"
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.leftMargin: 20
                Layout.rightMargin: 20
                Layout.bottomMargin: root.requireConsentCheckbox ? 10 : 14
                radius: Theme.rMd
                color: Theme.bgCanvas
                border.width: 1
                border.color: Theme.borderDefault
                clip: true

                Flickable {
                    id: agreementFlick
                    objectName: "assetConsentFlickable"
                    anchors.fill: parent
                    anchors.margins: 14
                    clip: true
                    contentWidth: width
                    contentHeight: agreementContent.implicitHeight + 8
                    boundsBehavior: Flickable.StopAtBounds
                    flickableDirection: Flickable.VerticalFlick

                    Controls.ScrollBar.vertical: Controls.ScrollBar {
                        policy: Controls.ScrollBar.AsNeeded
                    }

                    Column {
                        id: agreementContent
                        width: Math.max(120, agreementFlick.width - 14)
                        spacing: 10

                        Row {
                            width: parent.width
                            spacing: Theme.sp2
                            visible: root.licenseBadge !== "" || root.sizeText !== ""

                            Badge {
                                visible: root.licenseBadge !== ""
                                text: root.licenseBadge
                                tone: "warning"
                            }
                            Badge {
                                visible: root.sizeText !== ""
                                text: root.sizeText
                                tone: "neutral"
                            }
                        }

                        Column {
                            width: parent.width
                            spacing: 3
                            visible: root.sourceUrl !== ""

                            Text {
                                text: qsTr("Official download URL")
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsMicro
                                font.weight: Theme.weightMedium
                            }

                            Text {
                                id: urlLabel
                                width: parent.width
                                text: root.sourceUrl
                                wrapMode: Text.WrapAnywhere
                                color: Theme.primary
                                font.family: Theme.fontMono
                                font.pixelSize: Theme.fsMicro
                                font.underline: urlMouse.containsMouse

                                MouseArea {
                                    id: urlMouse
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.openUrlRequested(root.sourceUrl)
                                }
                            }
                        }

                        Column {
                            width: parent.width
                            spacing: 3
                            visible: root.destinationPath !== ""

                            Text {
                                text: qsTr("Save location")
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsMicro
                                font.weight: Theme.weightMedium
                            }

                            Text {
                                width: parent.width
                                text: root.destinationPath
                                wrapMode: Text.WrapAnywhere
                                color: Theme.textPrimary
                                font.family: Theme.fontMono
                                font.pixelSize: Theme.fsMicro
                            }
                        }

                        Rectangle {
                            width: parent.width
                            height: 1
                            color: Theme.borderDefault
                        }

                        Text {
                            objectName: "assetConsentBody"
                            width: parent.width
                            text: root.agreementText
                            wrapMode: Text.WordWrap
                            lineHeight: Theme.lhNormal
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            color: Theme.textSecondary
                        }
                    }
                }
            }

            // 3. Optional high-sensitivity consent checkbox (pinned above footer)
            Item {
                visible: root.requireConsentCheckbox
                Layout.fillWidth: true
                Layout.preferredHeight: root.requireConsentCheckbox ? Math.max(36, consentRow.implicitHeight + 10) : 0

                RowLayout {
                    id: consentRow
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.leftMargin: 20
                    anchors.rightMargin: 20
                    spacing: Theme.sp2

                    Checkbox {
                        id: consentBox
                        objectName: "assetConsentCheckbox"
                        Layout.alignment: Qt.AlignVCenter
                    }

                    Text {
                        Layout.fillWidth: true
                        text: root.consentCheckboxText
                        wrapMode: Text.WordWrap
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        lineHeight: Theme.lhNormal

                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: consentBox.flip()
                        }
                    }
                }
            }

            // 4. Pinned bottom footer (never scrolls)
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 56

                Rectangle {
                    anchors.fill: parent
                    color: Theme.bgCanvas
                    bottomLeftRadius: Theme.rLg
                    bottomRightRadius: Theme.rLg
                }
                Rectangle {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    height: 1
                    color: Theme.borderDefault
                }

                Button {
                    anchors.left: parent.left
                    anchors.leftMargin: 20
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.changeFolderText
                    variant: "ghost"
                    size: "sm"
                    onClicked: root.changeFolderRequested()
                }

                Row {
                    anchors.right: parent.right
                    anchors.rightMargin: 20
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Theme.sp2

                    Button {
                        objectName: "assetConsentDisagreeBtn"
                        text: root.disagreeText
                        variant: "secondary"
                        size: "sm"
                        onClicked: root.declined()
                    }
                    Button {
                        objectName: "assetConsentAgreeBtn"
                        text: root.agreeText
                        variant: "primary"
                        size: "sm"
                        enabled: !root.requireConsentCheckbox || consentBox.checked
                        onClicked: root.agreed()
                    }
                }
            }
        }
    }
}
