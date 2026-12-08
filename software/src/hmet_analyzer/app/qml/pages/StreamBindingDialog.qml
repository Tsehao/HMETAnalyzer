import QtQuick
import QtQuick.Layouts
import Theme
import components

// Bind one optional stream (GPS, IMU, external events, external video) to one recording
// (U2, mockups/pages/stream-binding.html, screens bind-file … bind-video).
// Steps: file -> columns -> time -> check; external video: file -> check.
// StreamBindingViewModel owns every value; this file shows them and sends choices back.
Dialog {
    id: root

    property var binding: null
    readonly property var d: root.binding ? root.binding.dialog : ({})
    readonly property string _step: d.step || "file"
    readonly property bool _video: d.role === "external_video"
    property bool _vmClosing: false

    title: qsTr("Bind extra data to %1").arg(d.recordingName || "")
    dialogWidth: 820
    returnToOrigin: false

    Connections {
        target: root.binding
        ignoreUnknownSignals: true
        function onDialogOpenRequested() { root.open() }
        function onDialogCloseRequested() {
            root._vmClosing = true
            root.close()
            root._vmClosing = false
        }
    }
    onRejected: if (!root._vmClosing && root.binding) root.binding.cancel()

    component Label: Text {
        color: Theme.textPrimary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsLabel
        font.weight: Theme.weightMedium
    }
    component Note: Text {
        color: Theme.textMuted
        wrapMode: Text.WordWrap
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsCaption
    }

    // ------------------------------------------------------------ data kind + steps
    RowLayout {
        width: parent.width
        spacing: Theme.sp3
        Label { text: qsTr("Data kind") }
        Segmented {
            Layout.preferredWidth: 480
            model: [qsTr("GPS"), qsTr("IMU"), qsTr("External events"), qsTr("External video")]
            currentIndex: root.d.roleIndex || 0
            enabled: root._step === "file" && !root.d.busy
            onActivated: (index) => root.binding.setRole(index)
        }
        Item { Layout.fillWidth: true }
    }

    Row {
        id: stepBar
        width: parent.width
        spacing: 6
        readonly property var labels: root.d.stepLabels || []
        Repeater {
            model: stepBar.labels
            delegate: Column {
                required property var modelData
                required property int index
                readonly property int current: root.d.stepIndex || 0
                width: (stepBar.width - (stepBar.labels.length - 1) * stepBar.spacing) / Math.max(1, stepBar.labels.length)
                spacing: 6
                Rectangle {
                    width: parent.width
                    height: 3
                    radius: 2
                    color: index <= parent.current ? Theme.primary : Theme.borderDefault
                    Behavior on color { ColorAnimation { duration: Theme.fade(Theme.motion.fast) } }
                }
                Text {
                    text: modelData
                    color: index === parent.current ? Theme.textPrimary : (index < parent.current ? Theme.textSecondary : Theme.textMuted)
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    font.weight: index === parent.current ? Theme.weightSemibold : Theme.weightRegular
                }
            }
        }
    }

    // ------------------------------------------------------------ step 1: file
    Column {
        visible: root._step === "file"
        width: parent.width
        spacing: Theme.sp2

        Label {
            text: root._video ? qsTr("Choose the video file") : qsTr("Files in this recording's folder")
        }
        Note {
            width: parent.width
            visible: root._video
            text: qsTr("Pick a video stored outside the project folder. It is linked, not copied.")
        }
        Note {
            width: parent.width
            visible: !root._video && root.d.filesLoading === true
            text: qsTr("Looking at the files…")
        }
        Note {
            width: parent.width
            visible: !root._video && root.d.filesLoading !== true && (root.d.files || []).length === 0
            text: qsTr("No unused file of this kind was found in the recording folder. Use Browse to pick one elsewhere.")
        }
        Column {
            width: parent.width
            visible: !root._video
            spacing: 4
            Repeater {
                model: root.d.files || []
                delegate: Rectangle {
                    required property var modelData
                    required property int index
                    width: parent.width
                    height: 40
                    radius: Theme.rSm
                    color: modelData.selected ? Theme.primarySubtle : (fileHover.hovered ? Theme.bgHover : Theme.bgSurface)
                    border.width: 1
                    border.color: modelData.selected ? Theme.primary : Theme.borderDefault
                    HoverHandler { id: fileHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler { onTapped: root.binding.chooseFile(index) }
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: Theme.sp3
                        anchors.rightMargin: Theme.sp3
                        spacing: Theme.sp2
                        Icon { name: "file"; size: 14; color: Theme.textSecondary }
                        Text {
                            Layout.fillWidth: true
                            text: modelData.name
                            elide: Text.ElideMiddle
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: modelData.selected ? Theme.weightSemibold : Theme.weightRegular
                        }
                        Badge { visible: modelData.hint !== ""; text: modelData.hint; tone: modelData.hintTone }
                        Text {
                            Layout.preferredWidth: 64
                            horizontalAlignment: Text.AlignRight
                            text: modelData.sizeText
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }
                }
            }
        }
        Row {
            spacing: Theme.sp2
            Button {
                text: qsTr("Browse…")
                icon: "folder"
                variant: "secondary"
                size: "sm"
                enabled: !root.d.busy
                onClicked: root.binding.browse()
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                visible: root._video && (root.d.fileName || "") !== ""
                text: root.d.fileName || ""
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
            }
        }
    }

    // ------------------------------------------------------------ step 2: columns
    Column {
        visible: root._step === "columns"
        width: parent.width
        spacing: Theme.sp2

        Note { width: parent.width; text: (root.d.fileName || "") + " · " + (root.d.readerText || "") }

        RowLayout {
            width: parent.width
            spacing: Theme.sp3
            Repeater {
                model: [
                    { t: qsTr("Field"), w: 150 }, { t: qsTr("Column in the file"), w: 200 },
                    { t: qsTr("Unit"), w: 160 }, { t: qsTr("Example"), w: -1 }, { t: qsTr("Match"), w: 56 }
                ]
                delegate: Text {
                    required property var modelData
                    Layout.preferredWidth: modelData.w > 0 ? modelData.w : -1
                    Layout.fillWidth: modelData.w < 0
                    text: modelData.t
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    font.weight: Theme.weightSemibold
                }
            }
        }

        Repeater {
            model: root.d.fields || []
            delegate: RowLayout {
                id: fieldRow
                required property var modelData
                required property int index
                width: parent.width
                height: 34
                spacing: Theme.sp3
                Text {
                    Layout.preferredWidth: 150
                    text: fieldRow.modelData.label + (fieldRow.modelData.required ? " *" : "")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                }
                Select {
                    Layout.preferredWidth: 200
                    size: "sm"
                    model: fieldRow.modelData.columnOptions
                    currentIndex: fieldRow.modelData.columnIndex
                    placeholderText: qsTr("Choose a column")
                    onActivated: (option) => root.binding.setColumn(fieldRow.index, option)
                }
                Item {
                    Layout.preferredWidth: 160
                    implicitHeight: 30
                    Select {
                        anchors.fill: parent
                        visible: fieldRow.modelData.unitOptions.length > 0
                        size: "sm"
                        model: fieldRow.modelData.unitOptions
                        currentIndex: fieldRow.modelData.unitIndex
                        placeholderText: qsTr("Choose a unit")
                        onActivated: (option) => root.binding.setUnit(fieldRow.index, option)
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        visible: fieldRow.modelData.unitOptions.length === 0
                        text: fieldRow.modelData.fixedUnit
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
                Text {
                    Layout.fillWidth: true
                    text: fieldRow.modelData.sample
                    elide: Text.ElideRight
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                    font.features: { "tnum": 1 }
                }
                Item {
                    Layout.preferredWidth: 56
                    implicitHeight: 22
                    Badge {
                        visible: fieldRow.modelData.confidenceText !== ""
                        text: fieldRow.modelData.confidenceText
                        tone: fieldRow.modelData.confidenceTone
                    }
                }
            }
        }
        InlineAlert {
            width: parent.width
            visible: (root.d.missingText || "") !== ""
            tone: "warning"
            title: qsTr("Still needed")
            text: root.d.missingText || ""
        }
    }

    // ------------------------------------------------------------ step 3: time
    Column {
        visible: root._step === "time"
        width: parent.width
        spacing: Theme.sp3

        Label { text: qsTr("How do the file's times match the recording?") }
        Column {
            width: parent.width
            spacing: Theme.sp2
            Repeater {
                model: [
                    { key: "utc", title: qsTr("Both use real date and time"), text: qsTr("Matched by clock time. Needs the recording's start time.") },
                    { key: "same_clock", title: qsTr("Same clock as the recording"), text: qsTr("Times count from the same start as the eye tracker.") },
                    { key: "manual", title: qsTr("Enter the recording's start time"), text: qsTr("Use when the recording has no real start time.") }
                ]
                delegate: RadioCard {
                    required property var modelData
                    width: parent.width
                    compact: true
                    title: modelData.title
                    description: modelData.key === "utc" && !root.d.utcKnown
                        ? qsTr("This recording has no real start time; choose another way.")
                        : modelData.text
                    enabled: modelData.key !== "utc" || root.d.utcKnown === true
                    checked: root.d.alignMode === modelData.key
                    onClicked: root.binding.setAlignmentMode(modelData.key)
                }
            }
        }
        Note {
            width: parent.width
            visible: root.d.utcKnown !== true
            text: qsTr("This recording has no real start time, so matching by date and time is not available.")
        }
        Row {
            width: parent.width
            spacing: Theme.sp3
            Column {
                visible: root.d.alignMode === "manual"
                width: (parent.width - Theme.sp3) / 2
                spacing: 6
                Label { text: qsTr("Recording start (date and time, with time zone)") }
                Input {
                    width: parent.width
                    placeholderText: "2025-12-01T10:04:31+08:00"
                    text: root.d.startText || ""
                    onTextChanged: if (root.binding && text !== root.d.startText) root.binding.setSessionStart(text)
                }
            }
            Column {
                width: (parent.width - Theme.sp3) / 2
                spacing: 6
                Label { text: qsTr("Then shift everything by (ms, may be negative)") }
                Input {
                    width: parent.width
                    text: root.d.offsetText || "0"
                    errorText: root.d.offsetValid === false ? qsTr("Enter a number") : ""
                    onTextChanged: if (root.binding && text !== root.d.offsetText) root.binding.setOffsetMs(text)
                }
            }
        }

        // Where the file's times fall against the recording.
        Column {
            width: parent.width
            spacing: 4
            visible: root.d.bar !== undefined && root.d.bar.valid === true
            Item {
                id: track
                width: parent.width
                height: 46
                Rectangle { anchors.verticalCenter: parent.verticalCenter; width: parent.width; height: 1; color: Theme.borderDefault }
                Rectangle {
                    x: track.width * (root.d.bar ? root.d.bar.recX || 0 : 0)
                    width: track.width * (root.d.bar ? root.d.bar.recW || 0 : 0)
                    y: 4; height: 16; radius: 3
                    color: Theme.primarySubtle
                    border.width: 1
                    border.color: Theme.primary
                    Text { anchors.centerIn: parent; text: qsTr("Recording"); color: Theme.primary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro }
                }
                Rectangle {
                    x: track.width * (root.d.bar ? root.d.bar.fileX || 0 : 0)
                    width: track.width * (root.d.bar ? root.d.bar.fileW || 0 : 0)
                    y: 26; height: 16; radius: 3
                    color: root.d.bar && root.d.bar.overlap ? Theme.successSubtle : Theme.dangerSubtle
                    border.width: 1
                    border.color: root.d.bar && root.d.bar.overlap ? Theme.success : Theme.danger
                    Text { anchors.centerIn: parent; text: qsTr("File"); color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro }
                }
            }
            Item {
                width: parent.width
                height: 14
                Repeater {
                    model: root.d.bar ? root.d.bar.axis || [] : []
                    delegate: Text {
                        required property var modelData
                        required property int index
                        x: Math.max(0, Math.min(parent.width - width, parent.width * index / 4 - width / 2))
                        text: modelData
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsMicro
                        font.features: { "tnum": 1 }
                    }
                }
            }
        }
        Note {
            width: parent.width
            visible: root.d.previewBusy === true
            text: qsTr("Reading the file's times…")
        }
        RowLayout {
            width: parent.width
            visible: root.d.preview !== undefined && root.d.preview.ready === true && (root.d.preview.noteText || "") !== ""
            spacing: 6
            Icon {
                visible: !!root.d.preview && root.d.preview.noteTone === "danger"
                Layout.alignment: Qt.AlignTop
                Layout.topMargin: 2
                name: "alert"
                size: 13
                color: Theme.danger
            }
            Note {
                Layout.fillWidth: true
                text: root.d.preview ? root.d.preview.noteText || "" : ""
                color: root.d.preview && root.d.preview.noteTone === "danger" ? Theme.textPrimary : Theme.textMuted
            }
        }
    }

    // ------------------------------------------------------------ step 4: check
    Column {
        visible: root._step === "check" && !root._video
        width: parent.width
        spacing: Theme.sp3

        Note {
            width: parent.width
            visible: root.d.previewBusy === true
            text: qsTr("Checking the file against the recording…")
        }
        Row {
            width: parent.width
            spacing: Theme.sp2
            visible: root.d.preview !== undefined && root.d.preview.ready === true
            Repeater {
                model: root.d.preview ? root.d.preview.kpis || [] : []
                delegate: Rectangle {
                    required property var modelData
                    width: (parent.width - 4 * Theme.sp2) / 5
                    height: 56
                    radius: Theme.rSm
                    color: Theme.bgSubtle
                    Column {
                        anchors.fill: parent
                        anchors.margins: Theme.sp2
                        spacing: 2
                        Row {
                            width: parent.width
                            spacing: 5
                            Rectangle {
                                visible: modelData.tone === "danger" || modelData.tone === "warning"
                                anchors.verticalCenter: parent.verticalCenter
                                width: 6
                                height: 6
                                radius: 3
                                color: modelData.tone === "danger" ? Theme.danger : Theme.warning
                            }
                            Text {
                                width: parent.width - (modelData.tone === "danger" || modelData.tone === "warning" ? 11 : 0)
                                text: modelData.label
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsMicro
                                elide: Text.ElideRight
                            }
                        }
                        Text {
                            text: modelData.value
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSection
                            font.weight: Theme.weightSemibold
                            font.features: { "tnum": 1 }
                        }
                    }
                }
            }
        }
        Column {
            width: parent.width
            spacing: 4
            Repeater {
                model: root.d.preview ? root.d.preview.issues || [] : []
                delegate: Row {
                    required property var modelData
                    width: parent.width
                    spacing: Theme.sp2
                    Icon {
                        name: modelData.tone === "success" ? "check" : "alert"
                        size: 14
                        color: modelData.tone === "success" ? Theme.success : modelData.tone === "danger" ? Theme.danger : Theme.warning
                    }
                    Text {
                        width: parent.width - 30
                        wrapMode: Text.WordWrap
                        text: modelData.title + (modelData.sub !== "" ? " · " + modelData.sub : "")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                    }
                }
            }
        }
        // First rows after conversion.
        Rectangle {
            width: parent.width
            visible: root.d.preview !== undefined && (root.d.preview.sampleRows || []).length > 0
            height: sampleGrid.implicitHeight + 2 * Theme.sp2
            radius: Theme.rSm
            color: Theme.bgSurface
            border.width: 1
            border.color: Theme.borderDefault
            clip: true
            Grid {
                id: sampleGrid
                x: Theme.sp3
                y: Theme.sp2
                readonly property var headers: root.d.preview ? root.d.preview.sampleHeaders || [] : []
                columns: Math.max(1, headers.length)
                columnSpacing: Theme.sp4
                rowSpacing: 4
                Repeater {
                    model: sampleGrid.headers
                    delegate: Text { required property var modelData; text: modelData; color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsMicro; font.weight: Theme.weightSemibold }
                }
                Repeater {
                    model: {
                        const rows = root.d.preview ? root.d.preview.sampleRows || [] : []
                        const flat = []
                        for (let i = 0; i < Math.min(rows.length, 5); i++)
                            for (let j = 0; j < rows[i].length; j++) flat.push(rows[i][j])
                        return flat
                    }
                    delegate: Text { required property var modelData; text: modelData; color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.features: { "tnum": 1 } }
                }
            }
        }
    }

    // External video: what was read from the file.
    Column {
        visible: root._step === "check" && root._video
        width: parent.width
        spacing: Theme.sp2
        Repeater {
            model: [
                { k: qsTr("File"), v: root.d.video ? root.d.video.path || "" : "" },
                { k: qsTr("Frame size"), v: root.d.video ? root.d.video.size || "" : "" },
                { k: qsTr("Video length"), v: root.d.video ? root.d.video.duration || "" : "" },
                { k: qsTr("Recording length"), v: root.d.video ? root.d.video.recording || "" : "" }
            ]
            delegate: RowLayout {
                required property var modelData
                width: parent.width
                Text { Layout.preferredWidth: 140; text: modelData.k; color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                Text { Layout.fillWidth: true; text: modelData.v; elide: Text.ElideMiddle; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel }
            }
        }
        Note {
            width: parent.width
            text: qsTr("The video is lined up with the recording later, on the Sync page.")
        }
    }

    // Results that will go out of date, and the batch option.
    Column {
        visible: root._step === "check"
        width: parent.width
        spacing: Theme.sp2
        InlineAlert {
            width: parent.width
            visible: root.d.preview !== undefined && (root.d.preview.dependents || []).length > 0
            tone: "warning"
            title: qsTr("These results were made with the current data")
            text: root.d.preview ? (root.d.preview.dependents || []).join(", ") : ""
        }
        Checkbox {
            visible: root.d.preview !== undefined && (root.d.preview.dependents || []).length > 0
            text: qsTr("Mark them out of date and bind the new file")
            checked: root.d.acceptStale === true
            onToggled: (value) => root.binding.setAcceptStale(value)
        }
        Checkbox {
            visible: !root._video
            text: qsTr("Then apply the same settings to other recordings")
            checked: root.d.applyToOthers === true
            onToggled: (value) => root.binding.setApplyToOthers(value)
        }
    }

    InlineAlert {
        width: parent.width
        visible: (root.d.error || "") !== "" || (root.d.previewError || "") !== ""
        tone: "danger"
        text: root.d.error || root.d.previewError || ""
    }

    footerContent: [
        Button {
            text: qsTr("Cancel")
            variant: "secondary"
            size: "sm"
            onClicked: root.close()
        },
        Button {
            visible: (root.d.stepIndex || 0) > 0
            text: qsTr("Back")
            variant: "secondary"
            size: "sm"
            enabled: root.d.busyKind !== "saving"
            onClicked: root.binding.back()
        },
        Button {
            visible: root._step !== "check"
            text: root.d.busyKind === "inspecting" ? qsTr("Reading…") : qsTr("Next")
            size: "sm"
            enabled: root.d.canNext === true
            onClicked: root.binding.next()
        },
        Button {
            visible: root._step === "check"
            text: root.d.busyKind === "saving" ? qsTr("Binding…") : qsTr("Bind")
            size: "sm"
            enabled: root.d.canSave === true
            onClicked: root.binding.save()
        }
    ]
}
