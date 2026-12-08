import QtQuick
import QtQuick.Layouts
import Theme
import components

// About sub-page inside Settings (Software, Core, Algorithms, Vision AI Models, Citation & License).
Column {
    id: root

    required property var vm

    // Licence badges warn only when the licence limits use; ordinary open licences stay neutral.
    function licenseTone(license) {
        return /non-?commercial|\bNC\b|redistribution|pending|BDD100K|Magic Leap/i.test(license || "") ? "warning" : "neutral"
    }

    spacing: Theme.sp4

    // ------------------------------------------------------------------
    // Card 1: Software & Core Foundation
    // ------------------------------------------------------------------
    Card {
        width: parent.width
        title: qsTr("Software & Core Foundation")

        // Brand hero row
        Rectangle {
            width: parent.width
            height: heroRow.implicitHeight + 2 * Theme.sp3
            radius: Theme.rMd
            color: Theme.bgSubtle
            border.width: 1
            border.color: Theme.borderDefault

            RowLayout {
                id: heroRow
                anchors.fill: parent
                anchors.margins: Theme.sp3
                spacing: Theme.sp3

                Rectangle {
                    Layout.preferredWidth: 42
                    Layout.preferredHeight: 42
                    Layout.alignment: Qt.AlignVCenter
                    radius: Theme.rMd
                    color: Theme.textPrimary

                    Text {
                        anchors.centerIn: parent
                        text: "H."
                        color: Theme.textOnPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: 16
                        font.weight: Font.Bold
                    }
                }

                Column {
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignVCenter
                    spacing: 2

                    Row {
                        spacing: Theme.sp2
                        Text {
                            text: root.vm.aboutSoftware.appName || "HMET Analyzer"
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSection
                            font.weight: Font.DemiBold
                        }
                        Badge {
                            text: root.vm.aboutSoftware.appVersion || ""
                            tone: "info"
                        }
                        Badge {
                            text: root.vm.aboutSoftware.license || "PolyForm Noncommercial 1.0.0"
                            tone: "neutral"
                        }
                    }

                    Text {
                        width: parent.width
                        elide: Text.ElideRight
                        text: qsTr("Release %1 · Author: %2 · %3")
                            .arg(root.vm.aboutSoftware.releaseDate || "")
                            .arg(root.vm.aboutSoftware.author || "Tsehao Huang")
                            .arg(root.vm.aboutSoftware.repositoryUrl || "")
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
            }
        }

        // Core engine + Rust native module
        RowLayout {
            width: parent.width
            spacing: Theme.sp3

            Column {
                Layout.fillWidth: true
                spacing: 2
                Text {
                    text: qsTr("Analysis Core Engine")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.Medium
                }
                Text {
                    text: root.vm.aboutSoftware.engineName || "HeadGaze Engine v01"
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }

            Badge {
                text: root.vm.aboutSoftware.engineVersion || "v1.2.0 · API v1"
                tone: "info"
            }
        }

        Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

        RowLayout {
            width: parent.width
            spacing: Theme.sp3

            Column {
                Layout.fillWidth: true
                spacing: 2
                Text {
                    text: qsTr("Rust Native Acceleration (hmet_native)")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.Medium
                }
                Text {
                    text: root.vm.aboutSoftware.nativeVersion || "NumPy reference fallback"
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }

            Badge {
                text: root.vm.aboutSoftware.nativeStatus || qsTr("NumPy Fallback")
                tone: root.vm.aboutSoftware.nativeAvailable ? "info" : "neutral"
            }
        }

        Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

        // Data Contract Schemas
        Text {
            text: qsTr("Data Contract Schemas")
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
        }

        Column {
            width: parent.width
            spacing: Theme.sp2

            Repeater {
                model: root.vm.aboutSchemas
                delegate: RowLayout {
                    required property var modelData
                    width: parent.width
                    spacing: Theme.sp3

                    Text {
                        Layout.fillWidth: true
                        text: modelData.name || ""
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                    Badge {
                        text: modelData.version || ""
                        tone: "neutral"
                    }
                }
            }
        }

        Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

        // Runtime Environment
        Text {
            text: qsTr("Runtime Environment")
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
        }

        Column {
            width: parent.width
            spacing: Theme.sp2

            Repeater {
                model: root.vm.aboutRuntimeEnv
                delegate: RowLayout {
                    required property var modelData
                    width: parent.width
                    spacing: Theme.sp3

                    Text {
                        Layout.preferredWidth: 160
                        text: modelData.label || ""
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                    Text {
                        Layout.fillWidth: true
                        text: modelData.value || ""
                        elide: Text.ElideMiddle
                        color: Theme.textPrimary
                        font.family: Theme.fontMono
                        font.pixelSize: Theme.fsCaption
                    }
                }
            }
        }
    }

    // ------------------------------------------------------------------
    // Card 2: Core Algorithms & Device Adapters
    // ------------------------------------------------------------------
    Card {
        width: parent.width
        title: qsTr("Core Algorithms & Device Adapters")

        Text {
            text: qsTr("Eye-Tracker Device Adapters")
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
        }

        Column {
            width: parent.width
            spacing: Theme.sp2

            Repeater {
                model: root.vm.aboutDeviceAdapters
                delegate: RowLayout {
                    required property var modelData
                    width: parent.width
                    spacing: Theme.sp3

                    Column {
                        Layout.fillWidth: true
                        spacing: 1
                        Text {
                            text: modelData.name || ""
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.Medium
                        }
                        Text {
                            text: qsTr("adapter_id: %1 · vendor: %2").arg(modelData.id || "").arg(modelData.vendor || "")
                            color: Theme.textMuted
                            font.family: Theme.fontMono
                            font.pixelSize: Theme.fsCaption
                        }
                    }

                    Badge {
                        text: "v" + (modelData.version || "")
                        tone: "info"
                    }
                }
            }
        }

        Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

        Text {
            text: qsTr("Data Preprocessing Operators Registry")
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
        }

        Column {
            width: parent.width
            spacing: Theme.sp2

            Repeater {
                model: root.vm.aboutPreprocessingMethods
                delegate: RowLayout {
                    required property var modelData
                    width: parent.width
                    spacing: Theme.sp2

                    Badge {
                        text: modelData.stage || ""
                        tone: "neutral"
                    }
                    Column {
                        Layout.fillWidth: true
                        spacing: 1
                        Text {
                            text: "%1 (%2)".arg(modelData.name || "").arg(modelData.id || "")
                            elide: Text.ElideRight
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Font.Medium
                        }
                        Text {
                            visible: modelData.status !== "Active"
                            text: modelData.status || ""
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsMicro
                        }
                    }
                    Badge {
                        text: modelData.version === "reserved" ? qsTr("Reserved") : ("v" + (modelData.version || "1.0.0"))
                        tone: modelData.version === "reserved" ? "warning" : "success"
                    }
                }
            }
        }

        Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

        Text {
            text: qsTr("Event Detection Algorithms")
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
        }

        Column {
            width: parent.width
            spacing: Theme.sp2

            Repeater {
                model: root.vm.aboutEventDetectors
                delegate: RowLayout {
                    required property var modelData
                    width: parent.width
                    spacing: Theme.sp3

                    Column {
                        Layout.fillWidth: true
                        spacing: 1
                        Text {
                            text: modelData.name || ""
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.Medium
                        }
                        Text {
                            text: "%1 · %2".arg(modelData.id || "").arg(modelData.events || "")
                            elide: Text.ElideRight
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }

                    Badge {
                        text: modelData.version || ""
                        tone: modelData.kind === "plugin" ? "neutral" : "info"
                    }
                }
            }
        }
    }

    // ------------------------------------------------------------------
    // Card 3: Vision & AI Model Components
    // ------------------------------------------------------------------
    Card {
        width: parent.width
        title: qsTr("Vision & AI Model Components")

        Text {
            text: qsTr("Video Synchronization & Gaze Projection")
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
        }

        Column {
            width: parent.width
            spacing: Theme.sp2

            Repeater {
                model: root.vm.aboutVisionSyncModels
                delegate: RowLayout {
                    required property var modelData
                    width: parent.width
                    spacing: Theme.sp3

                    Column {
                        Layout.fillWidth: true
                        spacing: 1
                        Text {
                            text: "%1 — %2".arg(modelData.name || "").arg(modelData.arch || "")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.Medium
                        }
                        Text {
                            text: "%1 · %2 · %3".arg(modelData.revision || "").arg(modelData.checkpoint || "").arg(modelData.role || "")
                            elide: Text.ElideRight
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }

                    Badge {
                        text: modelData.license || ""
                        tone: root.licenseTone(modelData.license)
                    }
                }
            }
        }

        Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

        Text {
            text: qsTr("AOI Segmentation, Localization & Tracking")
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
        }

        Column {
            width: parent.width
            spacing: Theme.sp2

            Repeater {
                model: root.vm.aboutVisionAoiModels
                delegate: RowLayout {
                    required property var modelData
                    width: parent.width
                    spacing: Theme.sp3

                    Column {
                        Layout.fillWidth: true
                        spacing: 1
                        Text {
                            text: "%1 — %2".arg(modelData.name || "").arg(modelData.arch || "")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.Medium
                        }
                        Text {
                            text: "%1 · %2 · %3".arg(modelData.revision || "").arg(modelData.checkpoint || "").arg(modelData.role || "")
                            elide: Text.ElideRight
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }

                    Badge {
                        text: modelData.license || ""
                        tone: root.licenseTone(modelData.license)
                    }
                }
            }
        }
    }

    // ------------------------------------------------------------------
    // Card 4: Scientific Citation & Open-Source Licensing
    // ------------------------------------------------------------------
    Card {
        width: parent.width
        title: qsTr("Scientific Citation & Open-Source Notices")
        actions: [
            Segmented {
                size: "sm"
                model: ["APA", "BibTeX"]
                currentIndex: root.vm.citationFormat === "bibtex" ? 1 : 0
                onActivated: (idx) => root.vm.setCitationFormat(idx === 1 ? "bibtex" : "apa")
            },
            Button {
                text: root.vm.citationCopied ? qsTr("Copied ✓") : qsTr("Copy Citation")
                icon: root.vm.citationCopied ? "check" : "file"
                variant: "secondary"
                size: "sm"
                onClicked: root.vm.copyCitation()
            }
        ]

        Text {
            width: parent.width
            wrapMode: Text.WordWrap
            text: qsTr("Cite HMET Analyzer in academic publications using the metadata from CITATION.cff:")
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
        }

        Rectangle {
            width: parent.width
            height: citationEdit.contentHeight + 24
            radius: Theme.rMd
            color: Theme.bgSubtle
            border.width: 1
            border.color: Theme.borderDefault

            TextEdit {
                id: citationEdit
                anchors.fill: parent
                anchors.margins: 12
                readOnly: true
                selectByMouse: true
                wrapMode: TextEdit.Wrap
                text: root.vm.citationText
                color: Theme.textPrimary
                font.family: Theme.fontMono
                font.pixelSize: Theme.fsCaption
                selectionColor: Theme.primaryBorder
                selectedTextColor: Theme.textPrimary
            }
        }

        Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

        Column {
            width: parent.width
            spacing: Theme.sp2

            RowLayout {
                width: parent.width
                spacing: Theme.sp2
                Text {
                    Layout.fillWidth: true
                    text: qsTr("Software License: PolyForm Noncommercial 1.0.0")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.Medium
                }
                Badge {
                    text: qsTr("Non-commercial Research")
                    tone: "info"
                }
            }

            Text {
                width: parent.width
                wrapMode: Text.WordWrap
                text: qsTr("Own code is licensed under PolyForm Noncommercial 1.0.0. Bundled or user-linked third-party vision models, weights, and tools retain their original licenses (see THIRD_PARTY_NOTICES.md).")
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
                lineHeight: 1.4
            }

            Flow {
                width: parent.width
                spacing: Theme.sp2

                Button {
                    text: qsTr("THIRD_PARTY_NOTICES.md")
                    icon: "file"
                    variant: "secondary"
                    size: "sm"
                    onClicked: root.vm.openRepoDocument("THIRD_PARTY_NOTICES.md")
                }
                Button {
                    text: qsTr("CITATION.cff")
                    icon: "info"
                    variant: "secondary"
                    size: "sm"
                    onClicked: root.vm.openRepoDocument("CITATION.cff")
                }
                Button {
                    text: qsTr("LICENSE")
                    icon: "shield"
                    variant: "secondary"
                    size: "sm"
                    onClicked: root.vm.openRepoDocument("LICENSE")
                }
            }
        }
    }
}
