import QtQuick
import QtQuick.Layouts
import Theme
import components

// AI assistant sub-page inside Settings: the AI assist switch, the models Start loads (with memory
// settings), and which local model fits this computer with optional downloads. The section always
// shows; with AI assist off its settings and downloads still work, only Start waits for the switch.
Column {
    id: root

    required property var vm

    readonly property var run: vm.assistantRun || ({})
    readonly property bool runBusy: root.run.state === "loading" || root.run.state === "ready"

    readonly property var rec: vm.assistantRecommendation || ({})
    readonly property int sourceIndex: vm.assistantSource === "huggingface" ? 1
        : (vm.assistantSource === "modelscope" ? 2 : 0)
    readonly property bool testing: vm.assistantTest.busy === true
    readonly property bool busy: vm.downloadBusy || vm.modelScanBusy || root.testing
    // The saved limit can be above what this card allows; the slider shows the limit in use.
    readonly property int capMib: Math.min(vm.assistantCapMib, vm.assistantCapMaxMib)

    function capLabel(mib) {
        return mib <= 0 ? qsTr("Processor only") : (Math.floor(mib / 1024 * 10 + 0.5) / 10).toFixed(1) + " GB"
    }

    spacing: Theme.sp4

    // AI assist master switch: off = no AI entry points and no AI services.
    Card {
        objectName: "aiAssistCard"
        width: parent.width
        color: "transparent"
        border.width: 0
        title: qsTr("AI assistant")

        RowLayout {
            objectName: "aiAssistRow"
            width: parent.width
            spacing: Theme.sp3
            Column {
                Layout.fillWidth: true
                spacing: 2
                Text { text: qsTr("AI assist"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.Medium }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: qsTr("The AI box in the top bar, help importing data from unsupported devices, the local model and docs search. When off, none of these appear and no model is loaded; the settings below are kept. Takes effect at once.")
                    color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                }
            }
            Switch {
                id: aiAssistSwitch
                objectName: "aiAssistSwitch"
                checked: root.vm.aiAssistEnabled
                // A model that is loading cannot be interrupted; switch off once it is ready.
                enabled: root.run.state !== "loading"
                onToggled: (v) => root.vm.requestAiAssistEnabled(v)
            }
            // The switch flips itself on a click; follow the view model again (a refused or confirmed change).
            Connections {
                target: root.vm
                function onAiAssistChanged() { aiAssistSwitch.checked = root.vm.aiAssistEnabled }
            }
        }
    }

    // Outside AI tools (Claude Code, Codex, ...) read the open project over local MCP. Hidden
    // when the app supplies no view model (the sandbox without the external connection).
    Card {
        id: externalCard
        objectName: "externalMcpCard"
        readonly property var ext: root.vm.externalMcp
        readonly property var st: ext ? (ext.state || ({})) : ({})
        visible: ext !== null && ext !== undefined
        width: parent.width
        color: "transparent"
        border.width: 0
        title: qsTr("External connection")
        actions: [
            Badge {
                objectName: "externalMcpBadge"
                text: externalCard.st.statusText || ""
                tone: externalCard.st.statusTone || "neutral"
            }
        ]

        RowLayout {
            width: parent.width
            spacing: Theme.sp3
            Column {
                Layout.fillWidth: true
                spacing: 2
                Text { text: qsTr("Allow outside AI tools"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.Medium }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: qsTr("Claude Code, Codex and other MCP tools on this computer can read the project open here while this app runs. They can only read, not change or run anything. Only this computer can connect, and only with the access key.")
                    color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                }
            }
            Switch {
                id: externalSwitch
                objectName: "externalMcpSwitch"
                checked: externalCard.st.enabled === true
                enabled: externalCard.st.aiOn === true
                onToggled: (v) => externalCard.ext.setEnabled(v)
            }
            Connections {
                target: externalCard.ext
                ignoreUnknownSignals: true
                function onStateChanged() { externalSwitch.checked = externalCard.st.enabled === true }
            }
        }

        Text {
            objectName: "externalMcpNote"
            width: parent.width
            visible: text !== ""
            wrapMode: Text.WordWrap
            text: externalCard.st.note || ""
            color: externalCard.st.statusTone === "danger" ? Theme.danger : Theme.textMuted
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
        }

        Column {
            width: parent.width
            spacing: Theme.sp2
            visible: externalCard.st.enabled === true && externalCard.st.aiOn === true

            Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

            RowLayout {
                width: parent.width
                spacing: Theme.sp3
                Column {
                    Layout.fillWidth: true
                    spacing: 2
                    Text { text: qsTr("Address"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.Medium }
                    Text {
                        objectName: "externalMcpUrl"
                        width: parent.width
                        elide: Text.ElideRight
                        text: externalCard.st.url || ("http://127.0.0.1:" + (externalCard.st.port || "") + "/mcp")
                        color: Theme.textSecondary; font.family: Theme.fontMono; font.pixelSize: Theme.fsCaption
                    }
                }
                Text { text: qsTr("Port"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                Input {
                    id: portInput
                    objectName: "externalMcpPort"
                    Layout.preferredWidth: 96
                    text: String(externalCard.st.port || "")
                    onAccepted: {
                        if (String(externalCard.st.port) !== portInput.text)
                            externalCard.ext.setPort(portInput.text)
                        portInput.text = String(externalCard.st.port || "")
                    }
                }
            }

            RowLayout {
                width: parent.width
                spacing: Theme.sp3
                Column {
                    Layout.fillWidth: true
                    spacing: 2
                    Text { text: qsTr("Access key"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.Medium }
                    Text {
                        objectName: "externalMcpKey"
                        width: parent.width
                        text: externalCard.st.keyText || ""
                        color: Theme.textSecondary; font.family: Theme.fontMono; font.pixelSize: Theme.fsCaption
                    }
                }
                Button {
                    objectName: "externalMcpNewKey"
                    text: qsTr("New key")
                    variant: "secondary"
                    size: "sm"
                    onClicked: externalCard.ext.regenerateKey()
                }
            }

            Column {
                width: parent.width
                spacing: Theme.sp2
                Text { text: qsTr("Copy the configuration for your tool"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.Medium }
                Row {
                    spacing: Theme.sp2
                    Button { objectName: "externalMcpCopyClaude"; text: "Claude Code"; variant: "secondary"; size: "sm"; enabled: externalCard.st.running === true; onClicked: externalCard.ext.copyConfig("claude") }
                    Button { objectName: "externalMcpCopyCodex"; text: "Codex"; variant: "secondary"; size: "sm"; enabled: externalCard.st.running === true; onClicked: externalCard.ext.copyConfig("codex") }
                    Button { objectName: "externalMcpCopyJson"; text: qsTr("JSON (other tools)"); variant: "secondary"; size: "sm"; enabled: externalCard.st.running === true; onClicked: externalCard.ext.copyConfig("json") }
                }
                Text {
                    objectName: "externalMcpNotice"
                    width: parent.width
                    visible: text !== ""
                    wrapMode: Text.WordWrap
                    text: externalCard.ext ? externalCard.ext.notice : ""
                    color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                }
            }

            Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

            Text { text: qsTr("Connected tools"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.Medium }
            Text {
                width: parent.width
                visible: text !== ""
                wrapMode: Text.WordWrap
                text: externalCard.st.clientsText || ""
                color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
            }
            Repeater {
                objectName: "externalMcpClients"
                model: externalCard.st.clients || []
                delegate: RowLayout {
                    required property var modelData
                    width: parent.width
                    spacing: Theme.sp2
                    Text {
                        Layout.fillWidth: true
                        elide: Text.ElideRight
                        text: modelData.name + (modelData.version ? " " + modelData.version : "")
                        color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                    }
                    Text { text: modelData.detail; color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption }
                }
            }
        }
    }

    // Models Start loads, memory settings, and Start / Stop.
    Card {
        objectName: "assistantRunCard"
        width: parent.width
        color: "transparent"
        border.width: 0
        title: qsTr("Model in use")
        actions: [
            Badge {
                objectName: "assistantRunBadge"
                text: root.run.badgeText || ""
                tone: root.run.tone === "danger" ? "danger" : (root.run.tone === "success" ? "success" : (root.run.tone === "info" ? "info" : "neutral"))
            }
        ]

        RowLayout {
            width: parent.width
            spacing: Theme.sp3
            Column {
                Layout.fillWidth: true
                spacing: 2
                Text { text: qsTr("Chat model"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.Medium }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: qsTr("Answers questions in the AI box and helps with custom device import. Only downloaded models are listed.")
                    color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                }
            }
            Select {
                objectName: "assistantChatSelect"
                Layout.preferredWidth: 260
                model: root.vm.assistantChatOptions
                currentIndex: root.vm.assistantChatIndex
                enabled: !root.runBusy
                onActivated: (idx) => root.vm.setAssistantChatModel(root.vm.assistantChatOptions[idx].key)
            }
        }

        RowLayout {
            width: parent.width
            spacing: Theme.sp3
            Column {
                Layout.fillWidth: true
                spacing: 2
                Text { text: qsTr("Also load the search model"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.Medium }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: root.vm.assistantEmbeddingText
                    color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                }
            }
            Switch {
                id: embeddingSwitch
                objectName: "assistantEmbeddingSwitch"
                checked: root.vm.assistantLoadEmbedding
                enabled: !root.runBusy
                onToggled: (v) => root.vm.setAssistantLoadEmbedding(v)
            }
        }

        RowLayout {
            width: parent.width
            spacing: Theme.sp3
            Column {
                Layout.fillWidth: true
                spacing: 2
                Text { text: qsTr("Context size"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.Medium }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: qsTr("How much text the model keeps in mind. Larger sizes use more graphics memory and leave fewer layers on the card.")
                    color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                }
            }
            Select {
                objectName: "assistantCtxSelect"
                Layout.preferredWidth: 160
                model: root.vm.assistantCtxOptions
                currentIndex: root.vm.assistantCtxIndex
                enabled: !root.runBusy
                onActivated: (idx) => root.vm.setAssistantCtxIndex(idx)
            }
        }

        Column {
            id: capColumn
            width: parent.width
            spacing: Theme.sp2
            visible: root.vm.assistantCapMaxMib > 0

            RowLayout {
                width: parent.width
                Column {
                    Layout.fillWidth: true
                    spacing: 2
                    Text {
                        text: qsTr("Graphics memory limit")
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Font.Medium
                    }
                    Text {
                        text: qsTr("The local model uses at most this much memory on the graphics card.")
                        width: parent.width
                        wrapMode: Text.WordWrap
                        color: Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
                Text {
                    objectName: "assistantCapValue"
                    text: root.capLabel(root.capMib)
                    color: Theme.textPrimary
                    font.family: Theme.fontMono
                    font.pixelSize: Theme.fsLabel
                }
            }

            Slider {
                objectName: "assistantCapSlider"
                width: parent.width
                from: 0
                to: root.vm.assistantCapMaxMib
                stepSize: 256
                enabled: !root.busy && !root.runBusy
                value: root.capMib
                onMoved: (v) => root.vm.setAssistantCapMib(Math.round(v))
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
                    objectName: "assistantRunTitle"
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: root.run.title || ""
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.Medium
                }
                Repeater {
                    model: root.run.lines || []
                    delegate: Text {
                        required property var modelData
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: modelData
                        color: root.run.state === "failed" ? Theme.danger : Theme.textMuted
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
                Text {
                    objectName: "assistantRunBlocked"
                    width: parent.width
                    visible: text !== ""
                    wrapMode: Text.WordWrap
                    text: root.run.blockedText || ""
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }
            Button {
                objectName: "assistantStartButton"
                visible: root.run.state !== "ready"
                text: root.run.state === "failed" ? qsTr("Try again") : qsTr("Start")
                icon: "run"
                variant: "primary"
                size: "sm"
                enabled: root.run.canStart === true
                loading: root.run.state === "loading"
                onClicked: root.vm.startAssistant()
            }
            Button {
                objectName: "assistantStopButton"
                visible: root.run.state === "ready"
                text: qsTr("Stop")
                variant: "secondary"
                size: "sm"
                enabled: root.run.canStop === true
                onClicked: root.vm.stopAssistant()
            }
        }

        // Switches flip themselves on a click; follow the view model again.
        Connections {
            target: root.vm
            function onAssistantRunChanged() { embeddingSwitch.checked = root.vm.assistantLoadEmbedding }
        }
    }

    Card {
        width: parent.width
        color: "transparent"
        border.width: 0
        title: qsTr("Local models")
        actions: [
            Badge {
                text: root.rec.tierText || ""
                tone: root.rec.tone === "warning" ? "warning" : "info"
                visible: text !== ""
            }
        ]

        InlineAlert {
            objectName: "assistantRecommendation"
            width: parent.width
            tone: root.rec.tone || "info"
            title: root.rec.summaryText || ""
            text: {
                const lines = []
                if (root.rec.placementText) lines.push(root.rec.placementText)
                if (root.rec.capText) lines.push(root.rec.capText)
                for (let i = 0; i < (root.rec.reasonTexts || []).length; i++)
                    lines.push(root.rec.reasonTexts[i])
                return lines.join("\n")
            }
        }

        Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

        Column {
            width: parent.width
            spacing: Theme.sp2

            Column {
                width: parent.width
                spacing: 2
                Text {
                    text: qsTr("Download source")
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.Medium
                }
                Text {
                    text: root.vm.assistantSourceText
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsCaption
                }
            }

            // Full width, so the three segments share the row evenly in every language.
            Segmented {
                objectName: "assistantSourceSegmented"
                width: parent.width
                model: [qsTr("Automatic"), qsTr("Hugging Face"), qsTr("ModelScope")]
                currentIndex: root.sourceIndex
                onActivated: (idx) => root.vm.setAssistantSource(["auto", "huggingface", "modelscope"][idx])
            }
        }

        Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

        Column {
            width: parent.width
            spacing: Theme.sp2

            Rectangle {
                objectName: "assistantRuntimeRow"
                width: parent.width
                height: runtimeLayout.implicitHeight + 2 * Theme.sp2
                radius: Theme.rMd
                color: Theme.bgCanvas
                border.width: 1
                border.color: Theme.borderDefault

                RowLayout {
                    id: runtimeLayout
                    anchors.fill: parent
                    anchors.margins: Theme.sp2
                    spacing: Theme.sp3

                    Column {
                        Layout.fillWidth: true
                        spacing: 2
                        Text {
                            text: root.vm.assistantRuntime.name || ""
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.Medium
                        }
                        Text {
                            text: (root.vm.assistantRuntime.sizeText || "") + " · " + qsTr("Runs the local model. Downloaded once.")
                            elide: Text.ElideRight
                            width: parent.width
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }

                    Badge {
                        text: root.vm.assistantRuntime.statusText || ""
                        tone: root.vm.assistantRuntime.installed ? "success" : "neutral"
                    }

                    Button {
                        objectName: "assistantRuntimeDownload"
                        visible: !root.vm.assistantRuntime.installed
                        text: qsTr("Download")
                        icon: "download"
                        variant: "secondary"
                        size: "sm"
                        enabled: !root.busy
                        onClicked: root.vm.requestRuntimeDownload()
                    }
                }
            }

            Repeater {
                model: root.vm.assistantModels
                delegate: Rectangle {
                    required property var modelData
                    width: parent.width
                    height: rowLayout.implicitHeight + 2 * Theme.sp2
                    radius: Theme.rMd
                    color: Theme.bgCanvas
                    border.width: 1
                    border.color: Theme.borderDefault

                    RowLayout {
                        id: rowLayout
                        anchors.fill: parent
                        anchors.margins: Theme.sp2
                        spacing: Theme.sp3

                        Column {
                            Layout.fillWidth: true
                            spacing: 2

                            Row {
                                spacing: Theme.sp2
                                Text {
                                    text: modelData.name || ""
                                    color: Theme.textPrimary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsLabel
                                    font.weight: Font.Medium
                                }
                                Badge {
                                    visible: !!modelData.recommended
                                    text: qsTr("Recommended")
                                    tone: "success"
                                }
                            }
                            Text {
                                text: (modelData.detail || "") + (modelData.sourceNote ? " · " + modelData.sourceNote : "")
                                color: Theme.textSecondary
                                font.family: Theme.fontMono
                                font.pixelSize: Theme.fsCaption
                            }
                            Text {
                                width: parent.width
                                text: (modelData.roleText || "") + " · " + (modelData.tierText || "") + " · " + (modelData.sizeText || "")
                                elide: Text.ElideRight
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsCaption
                            }
                        }

                        Badge {
                            text: modelData.statusText || ""
                            tone: modelData.installed ? "success" : "neutral"
                        }

                        Button {
                            objectName: "assistantTestButton"
                            visible: !!modelData.installed && modelData.role === "chat"
                            text: qsTr("Test")
                            icon: "run"
                            variant: "secondary"
                            size: "sm"
                            enabled: !root.busy && !root.runBusy
                            loading: root.testing && root.vm.assistantTest.modelKey === modelData.key
                            onClicked: root.vm.testLocalModel(modelData.key)
                        }

                        Button {
                            visible: !modelData.installed
                            text: qsTr("Download")
                            icon: "download"
                            variant: "secondary"
                            size: "sm"
                            enabled: !root.busy
                            onClicked: root.vm.requestLlmDownload(modelData.key)
                        }
                    }
                }
            }
        }

        InlineAlert {
            objectName: "assistantTestResult"
            width: parent.width
            visible: (root.vm.assistantTest.title || "") !== ""
            tone: root.vm.assistantTest.tone || "info"
            title: root.vm.assistantTest.title || ""
            text: (root.vm.assistantTest.lines || []).join("\n")
        }

        Text {
            width: parent.width
            text: root.vm.assistantNote
            wrapMode: Text.WordWrap
            color: Theme.textMuted
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
        }
    }
}
