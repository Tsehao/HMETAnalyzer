import QtQuick
import QtQuick.Layouts
import QtQuick.Shapes
import Theme
import components

// "Add unsupported data" wizard (X1, mockups/pages/custom-import.html).
// Steps: source -> notice -> analysing -> mapping -> check. The view model
// (CustomImportViewModel) owns every value; this file only shows them and sends
// the user's choices back. The dialog opens on vm.openRequested and closes on
// vm.closeRequested; Esc or Cancel ask the view model to drop the wizard.
Dialog {
    id: root

    required property var vm

    title: root.vm && root.vm.editing ? qsTr("Edit custom device mapping") : qsTr("Add unsupported data")
    dialogWidth: 900
    returnToOrigin: false

    readonly property string _step: root.vm ? root.vm.step : "source"

    // Small busy spinner (same drawing as Button's loading spinner).
    component Spin: Shape {
        id: spin
        width: 14
        height: 14
        ShapePath {
            strokeColor: Theme.primary
            strokeWidth: 2
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap
            PathAngleArc { centerX: 7; centerY: 7; radiusX: 6; radiusY: 6; startAngle: 0; sweepAngle: 270 }
        }
        NumberAnimation on rotation {
            from: 0
            to: 360
            duration: Theme.motion.loopShimmer
            loops: Animation.Infinite
            running: spin.visible && !Theme.reduceMotion
        }
    }
    property bool _vmClosing: false

    Connections {
        target: root.vm
        function onOpenRequested() { root.open() }
        function onCloseRequested() {
            root._vmClosing = true
            root.close()
            root._vmClosing = false
        }
    }
    onRejected: if (!root._vmClosing && root.vm) root.vm.cancel()

    // ------------------------------------------------------------ header: subtitle + steps
    Text {
        width: parent.width
        text: qsTr("Create an import rule for an eye tracker HMET does not support yet.")
        color: Theme.textSecondary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsLabel
    }

    Row {
        id: stepBar
        width: parent.width
        spacing: 6
        readonly property var labels: [qsTr("1 Source"), qsTr("2 Notice"), qsTr("3 Mapping"), qsTr("4 Check and save")]
        Repeater {
            model: stepBar.labels
            delegate: Column {
                required property var modelData
                required property int index
                readonly property int current: root.vm ? root.vm.stepIndex : 0
                width: (stepBar.width - 3 * stepBar.spacing) / 4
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

    // ------------------------------------------------------------ step 1: source
    Column {
        visible: root._step === "source"
        width: parent.width
        spacing: Theme.sp3

        Text {
            text: qsTr("Which device recorded the data?")
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Theme.weightMedium
        }
        Row {
            width: parent.width
            spacing: Theme.sp2
            Repeater {
                model: [
                    { key: "pupil_labs", title: qsTr("Pupil Labs"), text: qsTr("Neon, Invisible, Pupil Core") },
                    { key: "tobii", title: qsTr("Tobii"), text: qsTr("Pro Glasses 3, Glasses 2, Pro Lab export") },
                    { key: "other", title: qsTr("Other"), text: qsTr("Enter the maker and model") }
                ]
                delegate: RadioCard {
                    required property var modelData
                    width: (parent.width - 2 * Theme.sp2) / 3
                    title: modelData.title
                    description: modelData.text
                    checked: root.vm && root.vm.vendor === modelData.key
                    onClicked: root.vm.setVendor(modelData.key)
                }
            }
        }
        Row {
            width: parent.width
            spacing: Theme.sp3
            Column {
                visible: root.vm && root.vm.vendor === "other"
                width: (parent.width - Theme.sp3) / 2
                spacing: 6
                Text { text: qsTr("Maker"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Theme.weightMedium }
                Input {
                    width: parent.width
                    placeholderText: qsTr("e.g. Argus Science")
                    text: root.vm ? root.vm.vendorOther : ""
                    onTextChanged: if (root.vm && text !== root.vm.vendorOther) root.vm.setVendorOther(text)
                }
            }
            Column {
                width: (parent.width - Theme.sp3) / 2
                spacing: 6
                Row {
                    spacing: 4
                    Text { text: qsTr("Model"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Theme.weightMedium }
                    Text { text: qsTr("(optional)"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel }
                }
                Input {
                    width: parent.width
                    placeholderText: qsTr("e.g. Neon")
                    text: root.vm ? root.vm.modelName : ""
                    onTextChanged: if (root.vm && text !== root.vm.modelName) root.vm.setModelName(text)
                }
            }
        }
        Column {
            width: parent.width
            spacing: 6
            Text { text: qsTr("One sample recording folder"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Theme.weightMedium }
            RowLayout {
                width: parent.width
                spacing: Theme.sp2
                Input {
                    id: folderInput
                    Layout.fillWidth: true
                    placeholderText: qsTr("Select the folder of one recording…")
                    text: root.vm ? root.vm.folder : ""
                    // Typed paths are listed once typing pauses; Enter lists at once.
                    onEdited: folderTimer.restart()
                    onAccepted: { folderTimer.stop(); root.vm.setFolder(text) }
                    Timer {
                        id: folderTimer
                        interval: 600
                        onTriggered: root.vm.setFolder(folderInput.text)
                    }
                }
                Button {
                    text: qsTr("Browse…")
                    variant: "secondary"
                    size: "sm"
                    onClicked: root.vm.browseFolder()
                }
            }
            Text {
                width: parent.width
                wrapMode: Text.WordWrap
                text: qsTr("Pick the folder of a single recording as exported by the device software. Nothing in it is changed.")
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
        }
        Column {
            visible: root.vm && root.vm.folderFiles.length > 0
            width: parent.width
            spacing: 6
            Text { text: qsTr("Found in this folder"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Theme.weightMedium }
            Rectangle {
                width: parent.width
                height: fileRows.height
                radius: Theme.rMd
                color: "transparent"
                border.color: Theme.borderDefault
                Column {
                    id: fileRows
                    width: parent.width
                    Repeater {
                        model: root.vm ? root.vm.folderFiles : []
                        delegate: Item {
                            required property var modelData
                            required property int index
                            width: fileRows.width
                            height: 32
                            Rectangle {
                                visible: index > 0
                                width: parent.width; height: 1
                                color: Theme.borderDefault
                            }
                            Icon {
                                x: 12
                                anchors.verticalCenter: parent.verticalCenter
                                size: 14
                                name: modelData.kind === "video" ? "film" : (modelData.kind === "more" ? "more" : "table")
                                color: Theme.textMuted
                            }
                            Text {
                                x: 36
                                width: parent.width - 260
                                anchors.verticalCenter: parent.verticalCenter
                                elide: Text.ElideMiddle
                                text: modelData.name
                                color: modelData.kind === "more" ? Theme.textMuted : Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                            }
                            Text {
                                x: parent.width - 220
                                anchors.verticalCenter: parent.verticalCenter
                                text: modelData.kindText
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }
                            Text {
                                anchors.right: parent.right
                                anchors.rightMargin: 12
                                anchors.verticalCenter: parent.verticalCenter
                                text: modelData.size
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }
                        }
                    }
                }
            }
        }
    }

    // ------------------------------------------------------------ step 2: notice
    Column {
        visible: root._step === "notice"
        width: parent.width
        spacing: Theme.sp4

        Rectangle {
            width: parent.width
            height: noticeCol.height + 32
            radius: Theme.rMd
            color: Theme.bgSubtle
            border.color: Theme.borderDefault
            Icon {
                x: 18; y: 18
                name: "alert"
                size: 18
                color: Theme.warning
            }
            Column {
                id: noticeCol
                x: 50; y: 16
                width: parent.width - 68
                spacing: 8
                Text {
                    text: qsTr("Custom imports are not officially supported")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsBody
                    font.weight: Theme.weightSemibold
                }
                Repeater {
                    model: [
                        qsTr("HMET has not been tested with this device. The rule you build here may convert some values wrongly."),
                        qsTr("Suggestions come from the program and, when installed, a local AI model. Both can be wrong."),
                        qsTr("Check the mapping and the spot-check frames, and compare a few values with the device's own software before you analyse the data."),
                        qsTr("The project records which custom device rule was used for its recordings.")
                    ]
                    delegate: Text {
                        required property var modelData
                        width: noticeCol.width
                        wrapMode: Text.WordWrap
                        text: "•  " + modelData
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        lineHeight: Theme.lhNormal
                    }
                }
            }
        }
        Checkbox {
            text: qsTr("I understand that I need to check the converted data myself.")
            checkState: root.vm && root.vm.noticeAccepted ? Qt.Checked : Qt.Unchecked
            onToggled: (checked) => root.vm.setNoticeAccepted(checked)
        }
    }

    // ------------------------------------------------------------ step 3a: analysing
    Column {
        visible: root._step === "analysing"
        width: parent.width
        spacing: Theme.sp3

        Rectangle {
            width: parent.width
            height: 36
            radius: Theme.rMd
            color: Theme.bgCanvas
            Rectangle {
                x: 12
                anchors.verticalCenter: parent.verticalCenter
                width: 8; height: 8; radius: 4
                color: Theme.success
            }
            Text {
                x: 28
                width: parent.width - 40
                anchors.verticalCenter: parent.verticalCenter
                elide: Text.ElideRight
                text: root.vm ? root.vm.modelLine : ""
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
        }
        Column {
            width: parent.width
            Repeater {
                model: root.vm ? root.vm.progressRows : []
                delegate: Item {
                    required property var modelData
                    width: parent.width
                    height: 34
                    Item {
                        width: 18; height: 18
                        anchors.verticalCenter: parent.verticalCenter
                        Icon {
                            anchors.centerIn: parent
                            visible: modelData.state === "done"
                            name: "check-circle"
                            size: 16
                            color: Theme.success
                        }
                        Spin {
                            anchors.centerIn: parent
                            visible: modelData.state === "active"
                        }
                        Rectangle {
                            anchors.centerIn: parent
                            visible: modelData.state === "pending"
                            width: 12; height: 12; radius: 6
                            color: "transparent"
                            border.color: Theme.borderStrong
                            border.width: 1.5
                        }
                    }
                    Text {
                        x: 30
                        anchors.verticalCenter: parent.verticalCenter
                        text: modelData.label
                        color: modelData.state === "pending" ? Theme.textMuted : Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: modelData.state === "active" ? Theme.weightMedium : Theme.weightRegular
                    }
                    Text {
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        text: modelData.detail
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
            }
        }
        Text {
            width: parent.width
            wrapMode: Text.WordWrap
            text: qsTr("About 20 seconds with a local model. Without one the program fills the table on its own in under a second.")
            color: Theme.textMuted
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
        }
    }

    // ------------------------------------------------------------ step 3b: mapping
    Column {
        id: mappingStep
        visible: root._step === "mapping"
        width: parent.width
        spacing: Theme.sp3
        readonly property var files: root.vm ? root.vm.fileChoices : ({})

        Row {
            width: parent.width
            spacing: Theme.sp3
            Repeater {
                model: [
                    { kind: "gaze", label: qsTr("Gaze file"), options: "gazeOptions", index: "gazeIndex" },
                    { kind: "video", label: qsTr("Scene video"), options: "videoOptions", index: "videoIndex" },
                    { kind: "frames", label: qsTr("Frame times"), options: "framesOptions", index: "framesIndex" }
                ]
                delegate: Column {
                    required property var modelData
                    width: (parent.width - 2 * Theme.sp3) / 3
                    spacing: 6
                    Text { text: modelData.label; color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Theme.weightMedium }
                    Select {
                        width: parent.width
                        enabled: root.vm && !root.vm.working
                        model: mappingStep.files[modelData.options] || []
                        currentIndex: mappingStep.files[modelData.index] !== undefined ? mappingStep.files[modelData.index] : -1
                        placeholderText: qsTr("Choose a file")
                        onActivated: (index) => root.vm.chooseFile(modelData.kind, index)
                    }
                }
            }
        }

        // Mapping table
        Rectangle {
            width: parent.width
            height: mapCol.height
            radius: Theme.rMd
            color: "transparent"
            border.color: Theme.borderDefault
            clip: true
            readonly property real cField: 120
            readonly property real cColumn: 250
            readonly property real cConv: 170
            readonly property real cConf: 90
            readonly property real cSample: width - cField - cColumn - cConv - cConf - 5 * 12

            Column {
                id: mapCol
                width: parent.width
                Rectangle {
                    width: parent.width
                    height: 32
                    color: Theme.bgSubtle
                    Row {
                        x: 12
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 12
                        Repeater {
                            model: [
                                [qsTr("STANDARD FIELD"), mapCol.parent.cField],
                                [qsTr("COLUMN IN %1").arg((mappingStep.files.gazeName || qsTr("gaze file")).toUpperCase()), mapCol.parent.cColumn],
                                [qsTr("CONVERSION"), mapCol.parent.cConv],
                                [qsTr("SAMPLE VALUES"), mapCol.parent.cSample],
                                [qsTr("CONFIDENCE"), mapCol.parent.cConf]
                            ]
                            delegate: Text {
                                required property var modelData
                                width: modelData[1]
                                elide: Text.ElideRight
                                text: modelData[0]
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: 11
                                font.weight: Theme.weightMedium
                                font.letterSpacing: 0.4
                            }
                        }
                    }
                }
                Repeater {
                    model: root.vm ? root.vm.mappingRows : []
                    delegate: Rectangle {
                        id: mapRow
                        required property var modelData
                        readonly property var table: mapCol.parent
                        width: mapCol.width
                        height: 50
                        color: modelData.needsCheck ? "#FFFCF6" : "transparent"
                        Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }
                        Row {
                            x: 12
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 12
                            Text {
                                width: mapRow.table.cField
                                anchors.verticalCenter: parent.verticalCenter
                                text: mapRow.modelData.label
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Theme.weightSemibold
                            }
                            Row {
                                width: mapRow.table.cColumn
                                spacing: 6
                                anchors.verticalCenter: parent.verticalCenter
                                Select {
                                    width: mapRow.modelData.twoSources ? (parent.width - 6) / 2 : parent.width
                                    size: "sm"
                                    enabled: root.vm && !root.vm.working
                                    model: mapRow.modelData.sourceOptions
                                    currentIndex: mapRow.modelData.sourceIndex
                                    placeholderText: mapRow.modelData.twoSources ? qsTr("x column") : qsTr("Choose a column")
                                    onActivated: (index) => root.vm.chooseSource(mapRow.modelData.target, 0, index)
                                }
                                Select {
                                    visible: mapRow.modelData.twoSources
                                    width: (parent.width - 6) / 2
                                    size: "sm"
                                    enabled: root.vm && !root.vm.working
                                    model: mapRow.modelData.sourceOptions
                                    currentIndex: mapRow.modelData.sourceIndexY
                                    placeholderText: qsTr("y column")
                                    onActivated: (index) => root.vm.chooseSource(mapRow.modelData.target, 1, index)
                                }
                            }
                            Select {
                                width: mapRow.table.cConv
                                size: "sm"
                                anchors.verticalCenter: parent.verticalCenter
                                enabled: root.vm && !root.vm.working && mapRow.modelData.conversionOptions.length > 1
                                model: mapRow.modelData.conversionOptions
                                currentIndex: mapRow.modelData.conversionIndex
                                placeholderText: qsTr("Choose")
                                onActivated: (index) => root.vm.chooseConversion(mapRow.modelData.target, index)
                            }
                            Text {
                                width: mapRow.table.cSample
                                anchors.verticalCenter: parent.verticalCenter
                                elide: Text.ElideRight
                                text: mapRow.modelData.sample
                                color: Theme.textMuted
                                font.family: Theme.fontMono
                                font.pixelSize: 11
                            }
                            Item {
                                width: mapRow.table.cConf
                                height: 22
                                anchors.verticalCenter: parent.verticalCenter
                                Badge {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: mapRow.modelData.confidenceText
                                    tone: mapRow.modelData.confidenceTone
                                }
                            }
                        }
                    }
                }
            }
        }
        Text {
            visible: text !== ""
            width: parent.width
            wrapMode: Text.WordWrap
            text: root.vm ? root.vm.mappingNote : ""
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
        }
        Row {
            spacing: 6
            Icon { name: "info"; size: 14; color: Theme.textMuted; anchors.verticalCenter: parent.verticalCenter }
            Text {
                text: root.vm ? root.vm.mappingSource : ""
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
        }
    }

    // ------------------------------------------------------------ step 4: check and save
    Column {
        visible: root._step === "check"
        width: parent.width
        spacing: Theme.sp4

        Row {
            visible: root.vm && root.vm.busyKind === "check"
            spacing: Theme.sp2
            Spin { anchors.verticalCenter: parent.verticalCenter }
            Text {
                text: qsTr("Converting the first 1,000 samples and reading the spot-check frames…")
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        Row {
            visible: root.vm && root.vm.checkKpis.length > 0
            width: parent.width
            spacing: Theme.sp2
            Repeater {
                model: root.vm ? root.vm.checkKpis : []
                delegate: Rectangle {
                    required property var modelData
                    width: (parent.width - 4 * Theme.sp2) / 5
                    height: 58
                    radius: Theme.rMd
                    color: Theme.bgSubtle
                    border.color: Theme.borderDefault
                    Column {
                        x: 12; y: 9
                        spacing: 2
                        Row {
                            spacing: 5
                            Rectangle {
                                visible: modelData.tone === "danger" || modelData.tone === "warning"
                                anchors.verticalCenter: parent.verticalCenter
                                width: 6
                                height: 6
                                radius: 3
                                color: modelData.tone === "danger" ? Theme.danger : Theme.warning
                            }
                            Text { text: modelData.label; color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                        }
                        Text {
                            text: modelData.value
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: 18
                            font.weight: Theme.weightSemibold
                            font.features: { "tnum": 1 }
                        }
                    }
                }
            }
        }

        Column {
            visible: root.vm && root.vm.spotFrames.length > 0
            width: parent.width
            spacing: 8
            Text {
                text: qsTr("Spot-check frames: is the red dot where the person looked?")
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
                font.weight: Theme.weightMedium
            }
            Row {
                width: parent.width
                spacing: 8
                Repeater {
                    model: root.vm ? root.vm.spotFrames : []
                    delegate: Rectangle {
                        required property var modelData
                        width: (parent.width - 5 * 8) / 6
                        height: width * 3 / 4
                        radius: 6
                        color: "#111111"
                        clip: true
                        Image {
                            id: spot
                            anchors.fill: parent
                            source: modelData.url
                            fillMode: Image.PreserveAspectFit
                            asynchronous: true
                            cache: false
                        }
                        Rectangle {
                            visible: modelData.hasPoint && spot.status === Image.Ready
                            // Place the dot on the painted picture, not the tile (letterboxing).
                            readonly property real ox: (spot.width - spot.paintedWidth) / 2
                            readonly property real oy: (spot.height - spot.paintedHeight) / 2
                            x: ox + modelData.x * spot.paintedWidth - width / 2
                            y: oy + modelData.y * spot.paintedHeight - height / 2
                            width: 14; height: 14; radius: 7
                            color: Qt.rgba(0.86, 0.15, 0.15, 0.85)
                            border.color: "white"
                            border.width: 2
                        }
                        Text {
                            visible: modelData.url === ""
                            anchors.centerIn: parent
                            text: qsTr("No picture")
                            color: "#9CA3AF"
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                        Rectangle {
                            x: 6
                            anchors.bottom: parent.bottom
                            anchors.bottomMargin: 5
                            width: timeLabel.implicitWidth + 10
                            height: timeLabel.implicitHeight + 2
                            radius: 4
                            color: Qt.rgba(0, 0, 0, 0.5)
                            Text {
                                id: timeLabel
                                anchors.centerIn: parent
                                text: modelData.label
                                color: "white"
                                font.family: Theme.fontFamily
                                font.pixelSize: 10
                            }
                        }
                    }
                }
            }
        }

        Row {
            visible: root.vm && root.vm.checkItems.length > 0
            width: parent.width
            spacing: Theme.sp4
            Column {
                width: root.vm && !root.vm.checkBlocking ? (parent.width - Theme.sp4) / 2 : parent.width
                spacing: 0
                Text {
                    text: qsTr("Checks")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Theme.weightMedium
                    bottomPadding: 4
                }
                Repeater {
                    model: root.vm ? root.vm.checkItems : []
                    delegate: Item {
                        required property var modelData
                        required property int index
                        width: parent.width
                        height: checkText.height + 16
                        Rectangle {
                            visible: index > 0
                            width: parent.width; height: 1
                            color: Theme.borderDefault
                        }
                        Icon {
                            y: 9
                            size: 16
                            name: modelData.tone === "ok" ? "check-circle" : "alert"
                            color: modelData.tone === "ok" ? Theme.success : (modelData.tone === "warning" ? Theme.warning : Theme.danger)
                        }
                        Column {
                            id: checkText
                            x: 26; y: 8
                            width: parent.width - 26
                            spacing: 2
                            Text {
                                width: parent.width
                                wrapMode: Text.WordWrap
                                text: modelData.title
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                            }
                            Text {
                                visible: text !== ""
                                width: parent.width
                                wrapMode: Text.WordWrap
                                text: modelData.detail
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }
                        }
                    }
                }
            }
            Column {
                visible: root.vm && !root.vm.checkBlocking
                width: (parent.width - Theme.sp4) / 2
                spacing: 6
                Text { text: qsTr("Device name"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Theme.weightMedium }
                Input {
                    width: parent.width
                    placeholderText: qsTr("e.g. Lab Neon")
                    text: root.vm ? root.vm.deviceName : ""
                    onTextChanged: if (root.vm && text !== root.vm.deviceName) root.vm.setDeviceName(text)
                }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: qsTr("Shown as a device button when you create a project. You can rename or remove it later.")
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }
        }
        Row {
            visible: root.vm && root.vm.checkBlocking
            spacing: 6
            Icon { name: "info"; size: 14; color: Theme.textMuted; anchors.verticalCenter: parent.verticalCenter }
            Text {
                text: qsTr("Fix the problems in red before saving.")
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
        }
    }

    // ------------------------------------------------------------ error line (every step)
    RowLayout {
        visible: root.vm && root.vm.errorText !== ""
        width: parent.width
        spacing: 6
        Icon {
            Layout.alignment: Qt.AlignTop
            Layout.topMargin: 2
            name: "alert"
            size: 13
            color: Theme.danger
        }
        Text {
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            text: root.vm ? root.vm.errorText : ""
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
        }
    }

    footerContent: [
        Button {
            visible: root._step === "source" || root._step === "analysing"
            text: qsTr("Cancel")
            variant: "ghost"
            size: "sm"
            onClicked: root.vm.cancel()
        },
        Button {
            visible: root._step === "notice" || root._step === "mapping" || root._step === "check"
            text: root._step === "check" && root.vm && root.vm.checkBlocking ? qsTr("Back to mapping") : qsTr("Back")
            variant: root._step === "check" && root.vm && root.vm.checkBlocking ? "secondary" : "ghost"
            size: "sm"
            onClicked: root.vm.back()
        },
        Button {
            visible: root._step !== "analysing"
            text: root._step === "notice" ? qsTr("Analyse sample")
                : root._step === "mapping" ? qsTr("Check conversion")
                : root._step === "check" ? qsTr("Save device")
                : qsTr("Next")
            icon: root._step === "check" ? "save" : ""
            variant: "primary"
            size: "sm"
            enabled: root.vm && root.vm.canGoNext
            loading: root.vm && (root.vm.busyKind === "reselect" || root.vm.busyKind === "check")
            onClicked: root.vm.next()
        }
    ]
}
