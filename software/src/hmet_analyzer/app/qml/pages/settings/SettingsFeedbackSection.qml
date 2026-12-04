import QtQuick
import QtQuick.Layouts
import Theme
import components

// Feedback sub-page inside Settings (QR code, browser questionnaire link, and log folder guide).
Column {
    id: root

    required property var vm

    spacing: Theme.sp4

    // ------------------------------------------------------------------
    // Card 1: Bug Report & Suggestions (Left 1/3 QR + Right 2/3 Browser Link)
    // ------------------------------------------------------------------
    Card {
        width: parent.width
        title: qsTr("Bug Report & Suggestions")

        RowLayout {
            id: feedbackRow
            width: parent.width
            spacing: Theme.sp4

            // Left 1/3: Mobile QR code
            Rectangle {
                id: leftQrBox
                Layout.preferredWidth: Math.max(210, Math.round((feedbackRow.width - feedbackRow.spacing) / 3))
                Layout.minimumWidth: 210
                Layout.fillHeight: true
                implicitHeight: qrCol.implicitHeight + 2 * Theme.sp4
                radius: Theme.rMd
                color: Theme.bgSubtle
                border.width: 1
                border.color: Theme.borderDefault

                Column {
                    id: qrCol
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.margins: Theme.sp4
                    spacing: Theme.sp3

                    Rectangle {
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: 172
                        height: 172
                        radius: Theme.rMd
                        color: "#FFFFFF"
                        border.width: 1
                        border.color: Theme.borderDefault

                        Image {
                            anchors.fill: parent
                            anchors.margins: 10
                            visible: root.vm && root.vm.feedbackQrUrl !== ""
                            source: root.vm ? root.vm.feedbackQrUrl : ""
                            fillMode: Image.PreserveAspectFit
                            smooth: true
                            mipmap: true
                            asynchronous: false
                        }
                    }

                    Text {
                        width: parent.width
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.WordWrap
                        text: qsTr("Scan with mobile")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Font.DemiBold
                    }

                    Text {
                        width: parent.width
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.WordWrap
                        text: qsTr("Scan the QR code with your phone to fill out the feedback form.")
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        lineHeight: 1.4
                    }
                }
            }

            // Right 2/3: Open questionnaire link in browser
            Rectangle {
                id: rightLinkBox
                Layout.fillWidth: true
                Layout.preferredWidth: Math.max(280, feedbackRow.width - feedbackRow.spacing - leftQrBox.Layout.preferredWidth)
                Layout.fillHeight: true
                implicitHeight: linkCol.implicitHeight + 2 * Theme.sp4
                radius: Theme.rMd
                color: Theme.bgSubtle
                border.width: 1
                border.color: Theme.borderDefault

                Column {
                    id: linkCol
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: Theme.sp4
                    spacing: Theme.sp3

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp2

                        Text {
                            Layout.fillWidth: true
                            wrapMode: Text.WordWrap
                            text: qsTr("Open Questionnaire in Browser")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.DemiBold
                        }

                        Badge {
                            text: qsTr("Recommended on PC")
                            tone: "info"
                        }
                    }

                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: qsTr("Click the link or button below to open the feedback questionnaire in your default browser. Submitting from desktop makes it easier to attach screenshots and log files.")
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        lineHeight: 1.45
                    }

                    Rectangle {
                        width: parent.width
                        height: urlText.implicitHeight + 2 * Theme.sp3
                        radius: Theme.rMd
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault

                        Text {
                            id: urlText
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            anchors.margins: Theme.sp3
                            wrapMode: Text.WrapAnywhere
                            textFormat: Text.StyledText
                            text: "<a href=\"" + root.vm.feedbackUrl + "\" style=\"color: " + Theme.primary + "; text-decoration: underline;\">" + root.vm.feedbackUrl + "</a>"
                            font.family: Theme.fontMono
                            font.pixelSize: Theme.fsCaption
                            onLinkActivated: (url) => root.vm.openExternalUrl(url)

                            HoverHandler {
                                cursorShape: parent.hoveredLink !== "" ? Qt.PointingHandCursor : Qt.ArrowCursor
                            }
                        }
                    }

                    Flow {
                        width: parent.width
                        spacing: Theme.sp2

                        Button {
                            text: qsTr("Open in Browser")
                            icon: "globe"
                            variant: "primary"
                            size: "sm"
                            onClicked: root.vm.openExternalUrl(root.vm.feedbackUrl)
                        }

                        Button {
                            text: root.vm.feedbackLinkCopied ? qsTr("Copied ✓") : qsTr("Copy Link")
                            icon: root.vm.feedbackLinkCopied ? "check" : "link"
                            variant: "secondary"
                            size: "sm"
                            onClicked: root.vm.copyFeedbackUrl()
                        }
                    }

                    Rectangle {
                        width: parent.width
                        height: 1
                        color: Theme.borderDefault
                    }

                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: qsTr("Including your software version (%1), steps to reproduce, and screenshots helps us investigate faster.")
                            .arg((root.vm && root.vm.aboutSoftware && root.vm.aboutSoftware.appVersion) ? root.vm.aboutSoftware.appVersion : "")
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                        lineHeight: 1.4
                    }
                }
            }
        }
    }

    // ------------------------------------------------------------------
    // Card 2: How to Find Log Files (logs)
    // ------------------------------------------------------------------
    Card {
        width: parent.width
        title: qsTr("How to Find Log Files (logs)")
        actions: [
            Button {
                text: qsTr("Open Log Folder")
                icon: "folder"
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.openLogFolder()
            }
        ]

        Rectangle {
            width: parent.width
            height: logDirCol.implicitHeight + 2 * Theme.sp3
            radius: Theme.rMd
            color: Theme.bgSubtle
            border.width: 1
            border.color: Theme.borderDefault

            Column {
                id: logDirCol
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: Theme.sp3
                spacing: 4

                Text {
                    text: qsTr("Current log directory")
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }

                TextEdit {
                    id: logPathEdit
                    width: parent.width
                    height: Math.max(18, contentHeight)
                    readOnly: true
                    selectByMouse: true
                    wrapMode: TextEdit.WrapAnywhere
                    text: root.vm ? root.vm.resolvedLogFolder : ""
                    color: Theme.textPrimary
                    font.family: Theme.fontMono
                    font.pixelSize: Theme.fsCaption
                    selectionColor: Theme.primaryBorder
                    selectedTextColor: Theme.textPrimary
                }
            }
        }

        Column {
            width: parent.width
            spacing: Theme.sp2

            Repeater {
                model: [
                    qsTr("1. Default path: on Windows, logs are saved under %1 (or the custom path set in Settings → Storage → Log location). Click \"Open Log Folder\" above to open it directly.")
                        .arg("%LOCALAPPDATA%\\HMET Analyzer\\logs"),
                    qsTr("2. Which files to attach: app.log (general runtime log), error.log (error details), and pipeline.log (analysis pipeline log)."),
                    qsTr("3. Uploading to Wenjuanxing: rename .log files to .txt or compress them into a .zip archive before uploading (max 20 MB per file).")
                ]
                delegate: Text {
                    required property string modelData
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: modelData
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    lineHeight: 1.45
                }
            }
        }
    }
}
