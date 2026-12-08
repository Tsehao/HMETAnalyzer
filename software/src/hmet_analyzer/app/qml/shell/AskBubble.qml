import QtQuick
import Theme
import components

// AI conversation bubble (U1). Hosted by ShellView in its own transparent widget, placed so the
// field rectangle below lies exactly over the top-bar AskField. Opening grows the bubble out of
// that rectangle (left and down); closing shrinks it back into the field. One parameter `t`
// (0 = field, 1 = full bubble) drives position, size and corner radius, so a reversal halfway
// continues from the current frame (M9). Content fades in after half the growth and out in
// the first 30% of the shrink (ContentReveal rule). Reduced motion: no growth, short fades only.
// ShellView sets fieldW / fieldH / maxPanelH and hides the widget on closeFinished.
Item {
    id: root
    objectName: "askBubble"

    readonly property int margin: 24
    readonly property int panelW: 520
    property real fieldW: 340
    property real fieldH: 34
    property real maxPanelH: 560

    readonly property int rowH: 46
    readonly property int headH: 36
    readonly property int footH: 34
    readonly property int minPanelH: 220
    readonly property var ask: shell.ask
    readonly property int messageCount: root.ask ? root.ask.count : 0
    readonly property bool busy: root.ask ? root.ask.busy : false
    // Height the bubble wants: its rows plus the conversation, within min/max.
    readonly property real panelH: Math.max(minPanelH, Math.min(maxPanelH,
        rowH + headH + footH + 12 + (messageCount > 0 ? msgColumn.height + 16 : 120)))
    // Follows panelH smoothly while open (a new message makes the bubble taller).
    property real shownH: panelH
    Behavior on shownH {
        enabled: root.t >= 1
        NumberAnimation {
            duration: Theme.move(Theme.motion.fast)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
    }

    // The top-bar field, in this item's coordinates: the bubble's top-right corner sits 6 px
    // outside the field's top-right corner.
    readonly property real fieldX: margin + panelW - 6 - fieldW
    readonly property real fieldY: margin + 6

    property real t: 0
    property bool _hidden: true

    signal closeFinished()

    width: panelW + 2 * margin
    height: maxPanelH + 2 * margin

    function _lerp(a, b) { return a + (b - a) * root.t }

    Connections {
        target: shell
        function onAskOpenChanged() {
            if (shell.askOpen)
                root._open()
            else
                root._close()
        }
    }

    function _open() {
        // Fresh open: start from the field. Reopen while closing: carry on from the current frame.
        const fresh = root._hidden && !closeAnim.running
        root._hidden = false
        closeAnim.stop()
        reducedClose.stop()
        if (Theme.reduceMotion) {
            root.t = 1
            content.opacity = 1
            if (fresh)
                group.opacity = 0
            reducedOpen.restart()
        } else {
            group.opacity = 1
            if (fresh) {
                root.t = 0
                content.opacity = 0
            }
            contentWait.duration = content.opacity > 0.01 ? 0 : Theme.motion.emphasis / 2
            openAnim.restart()
        }
        input.forceActiveFocus()
        Qt.callLater(root._scrollToEnd)
    }

    function _close() {
        openAnim.stop()
        reducedOpen.stop()
        input.focus = false
        if (Theme.reduceMotion)
            reducedClose.restart()
        else
            closeAnim.restart()
    }

    function _finishClose() {
        if (shell.askOpen)
            return
        root._hidden = true
        root.closeFinished()
    }

    function _scrollToEnd() {
        flick.contentY = Math.max(0, flick.contentHeight - flick.height)
    }

    function _send() {
        if (root.ask === null || input.text.trim() === "")
            return
        if (root.ask.submit(input.text))
            input.text = ""
    }

    ParallelAnimation {
        id: openAnim
        NumberAnimation {
            target: root; property: "t"; to: 1
            duration: Theme.motion.emphasis
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.expand
        }
        SequentialAnimation {
            PauseAnimation { id: contentWait; duration: 0 }
            NumberAnimation {
                target: content; property: "opacity"; to: 1
                duration: Theme.motion.fast
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
        }
    }

    ParallelAnimation {
        id: closeAnim
        NumberAnimation {
            target: root; property: "t"; to: 0
            duration: Theme.motion.trail
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
        NumberAnimation {
            target: content; property: "opacity"; to: 0
            duration: Math.round(Theme.motion.trail * 0.3)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
        }
        onFinished: root._finishClose()
    }

    NumberAnimation {
        id: reducedOpen
        target: group; property: "opacity"; to: 1
        duration: Theme.fade(Theme.motion.base)
    }
    NumberAnimation {
        id: reducedClose
        target: group; property: "opacity"; to: 0
        duration: Theme.fade(Theme.motion.fast)
        onFinished: root._finishClose()
    }

    Connections {
        target: root.ask
        ignoreUnknownSignals: true
        function onMessagesChanged() { Qt.callLater(root._scrollToEnd) }
    }

    Item {
        id: group
        anchors.fill: parent

        // The bubble: geometry from t.
        Item {
            id: bubble
            objectName: "askBubbleFrame"
            x: root._lerp(root.fieldX, root.margin)
            y: root._lerp(root.fieldY, root.margin)
            width: root._lerp(root.fieldW, root.panelW)
            height: root._lerp(root.fieldH, root.shownH)
            readonly property real radius: root._lerp(root.fieldH / 2, 16)

            // Layered vector shadow (no MultiEffect in QQuickWidget; see TaskCentrePanel).
            Repeater {
                model: [[-6, 4, 12, 0.025], [-4, 4, 8, 0.04], [-2, 2, 4, 0.06]]
                Rectangle {
                    required property var modelData
                    x: modelData[0]; y: modelData[1] - 2
                    width: bubble.width - 2 * modelData[0]
                    height: bubble.height + modelData[2]
                    radius: bubble.radius - modelData[0]
                    color: Qt.rgba(0.0588, 0.0902, 0.1647, modelData[3] * root.t + 0.0)
                }
            }

            Rectangle {
                id: frame
                anchors.fill: parent
                radius: bubble.radius
                color: Theme.bgSurface
                border.width: 1
                border.color: Theme.borderDefault
                clip: true

                // Reopen while shrinking: a press anywhere on the bubble grows it back.
                TapHandler {
                    enabled: !shell.askOpen
                    onTapped: shell.openAsk()
                }

                // Generating: a slow flowing colour band along the top edge. Reduced motion: still.
                Item {
                    id: band
                    objectName: "askGeneratingBand"
                    // Inset so the band stays inside the rounded corners.
                    x: bubble.radius * 0.7
                    width: parent.width - 2 * x
                    height: 2
                    clip: true
                    visible: root.busy
                    Rectangle {
                        id: bandFill
                        width: band.width * 3
                        height: 2
                        gradient: Gradient {
                            orientation: Gradient.Horizontal
                            GradientStop { position: 0.0; color: "#4F7BF7" }
                            GradientStop { position: 0.25; color: "#9B6CF0" }
                            GradientStop { position: 0.5; color: "#F0679E" }
                            GradientStop { position: 0.75; color: "#F2A541" }
                            GradientStop { position: 1.0; color: "#4F7BF7" }
                        }
                        NumberAnimation on x {
                            running: band.visible && !Theme.reduceMotion
                            loops: Animation.Infinite
                            from: 0; to: -band.width * 2
                            duration: Theme.motion.loopSweep
                        }
                    }
                }

                // Field row: the top-bar field's twin, always at the top.
                Item {
                    id: askRow
                    width: parent.width
                    height: Math.min(root.rowH, bubble.height)

                    AiStar {
                        id: rowStar
                        x: root._lerp(10, 14)
                        anchors.verticalCenter: parent.verticalCenter
                        size: 18
                    }
                    TextInput {
                        id: input
                        objectName: "askBubbleInput"
                        x: rowStar.x + rowStar.width + 8
                        anchors.verticalCenter: parent.verticalCenter
                        width: enterKbd.x - x - 8
                        clip: true
                        color: Theme.textPrimary
                        selectionColor: Theme.primaryBorder
                        selectedTextColor: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsBody
                        Accessible.role: Accessible.EditableText
                        Accessible.name: qsTr("Ask HMET")
                        Keys.onReturnPressed: root._send()
                        Keys.onEnterPressed: root._send()
                        Keys.onEscapePressed: shell.dismissAsk()
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: input.text === ""
                            width: parent.width
                            elide: Text.ElideRight
                            text: root.messageCount > 0 ? qsTr("Continue the conversation…") : qsTr("Ask HMET…")
                            color: Theme.textMuted
                            font: input.font
                        }
                    }
                    Rectangle {
                        id: enterKbd
                        anchors.right: parent.right
                        anchors.rightMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        width: enterText.implicitWidth + 10
                        height: 18
                        radius: Theme.rXs
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault
                        Text {
                            id: enterText
                            anchors.centerIn: parent
                            text: content.opacity > 0.5 ? "Enter" : "Ctrl K"
                            font.family: Theme.fontMono
                            font.pixelSize: 11
                            font.weight: Theme.weightSemibold
                            color: Theme.textMuted
                        }
                    }
                    Rectangle {
                        anchors.bottom: parent.bottom
                        width: parent.width
                        height: 1
                        color: Theme.borderDefault
                        opacity: content.opacity
                    }
                }

                // Header, conversation, footer.
                Item {
                    id: content
                    objectName: "askBubbleContent"
                    y: root.rowH
                    width: root.panelW
                    height: root.shownH - root.rowH
                    opacity: 0

                    Item {
                        id: head
                        width: parent.width
                        height: root.headH
                        Text {
                            x: 14
                            anchors.verticalCenter: parent.verticalCenter
                            text: qsTr("HMET assistant · local")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                        Button {
                            objectName: "askNewChat"
                            anchors.right: parent.right
                            anchors.rightMargin: 10
                            anchors.verticalCenter: parent.verticalCenter
                            text: qsTr("New chat")
                            variant: "secondary"
                            size: "sm"
                            enabled: root.messageCount > 0
                            onClicked: {
                                root.ask.newChat()
                                input.forceActiveFocus()
                            }
                        }
                    }

                    Flickable {
                        id: flick
                        y: root.headH
                        x: 14
                        width: parent.width - 28
                        height: parent.height - root.headH - root.footH
                        contentWidth: width
                        contentHeight: Math.max(height, msgColumn.height + 12)
                        clip: true
                        boundsBehavior: Flickable.StopAtBounds

                        Text {
                            objectName: "askEmptyText"
                            visible: root.messageCount === 0
                            width: flick.width
                            anchors.verticalCenter: parent.verticalCenter
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.WordWrap
                            text: qsTr("Ask how to use the software, what is in this project, or where to find a page.")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsControl
                        }

                        Column {
                            id: msgColumn
                            objectName: "askMessages"
                            width: flick.width
                            spacing: 12
                            topPadding: 4

                            Repeater {
                                model: root.ask ? root.ask.messages : []
                                delegate: Item {
                                    id: msg
                                    required property var modelData
                                    required property int index
                                    readonly property bool mine: modelData.role === "user"
                                    readonly property var action: modelData.action || null
                                    readonly property var sources: modelData.sources || []
                                    property bool sourcesOpen: false
                                    width: msgColumn.width
                                    height: mine ? userBox.height : botRow.height

                                    Rectangle {
                                        id: userBox
                                        visible: msg.mine
                                        anchors.right: parent.right
                                        width: Math.min(userText.implicitWidth, msg.width * 0.8) + 24
                                        height: userText.height + 16
                                        radius: 14
                                        color: Theme.bgSubtle
                                        Text {
                                            id: userText
                                            x: 12; y: 8
                                            width: Math.min(implicitWidth, msg.width * 0.8)
                                            wrapMode: Text.Wrap
                                            text: msg.modelData.text
                                            color: Theme.textPrimary
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsBody
                                        }
                                    }

                                    Row {
                                        id: botRow
                                        visible: !msg.mine
                                        spacing: 10
                                        AiStar { size: 16; y: 2 }
                                        Column {
                                            id: botColumn
                                            width: msg.width * 0.88 - 26
                                            spacing: 8

                                            Text {
                                                objectName: "askStatus"
                                                visible: !!msg.modelData.status && !msg.modelData.text
                                                width: parent.width
                                                text: msg.modelData.status || ""
                                                color: Theme.textMuted
                                                font.family: Theme.fontFamily
                                                font.pixelSize: Theme.fsCaption
                                            }

                                            Text {
                                                visible: !!msg.modelData.text || (msg.modelData.streaming && !msg.modelData.status)
                                                width: parent.width
                                                wrapMode: Text.Wrap
                                                textFormat: Text.PlainText
                                                text: msg.modelData.text + (msg.modelData.streaming ? " ▍" : "")
                                                color: msg.modelData.failed ? Theme.danger : Theme.textPrimary
                                                font.family: Theme.fontFamily
                                                font.pixelSize: Theme.fsBody
                                            }

                                            // Action card: page changes show as done at once; work waits for Run.
                                            Rectangle {
                                                objectName: "askAction"
                                                visible: msg.action !== null
                                                width: parent.width
                                                height: actionCol.height + 16
                                                radius: 10
                                                color: Theme.bgSubtle
                                                border.color: Theme.borderDefault
                                                Column {
                                                    id: actionCol
                                                    x: 10; y: 8
                                                    width: parent.width - 20
                                                    spacing: 6
                                                    Text {
                                                        width: parent.width
                                                        wrapMode: Text.Wrap
                                                        text: msg.action ? msg.action.label : ""
                                                        color: Theme.textPrimary
                                                        font.family: Theme.fontFamily
                                                        font.pixelSize: Theme.fsControl
                                                    }
                                                    Text {
                                                        visible: !!msg.action && msg.action.state !== "proposed"
                                                        text: !msg.action ? ""
                                                              : msg.action.state === "done" ? qsTr("Done")
                                                              : msg.action.state === "dismissed" ? qsTr("Not run")
                                                              : qsTr("Could not run this here. Use the page itself.")
                                                        color: msg.action && msg.action.state === "failed" ? Theme.danger : Theme.textMuted
                                                        font.family: Theme.fontFamily
                                                        font.pixelSize: Theme.fsCaption
                                                    }
                                                    Row {
                                                        visible: !!msg.action && msg.action.state === "proposed"
                                                        spacing: 8
                                                        Button {
                                                            objectName: "askActionRun"
                                                            text: qsTr("Run")
                                                            size: "sm"
                                                            onClicked: root.ask.runAction(msg.index)
                                                        }
                                                        Button {
                                                            text: qsTr("Cancel")
                                                            variant: "secondary"
                                                            size: "sm"
                                                            onClicked: root.ask.dismissAction(msg.index)
                                                        }
                                                    }
                                                }
                                            }

                                            // Passages the answer used; titles first, text on demand.
                                            Column {
                                                objectName: "askSources"
                                                visible: msg.sources.length > 0 && !msg.modelData.streaming
                                                width: parent.width
                                                spacing: 4
                                                Text {
                                                    text: (msg.sourcesOpen ? "▾ " : "▸ ")
                                                          + qsTr("Sources (%1)").arg(msg.sources.length)
                                                          + (msg.modelData.sourceMethod === "keyword" ? " · " + qsTr("keyword search") : "")
                                                    color: Theme.textMuted
                                                    font.family: Theme.fontFamily
                                                    font.pixelSize: Theme.fsCaption
                                                    MouseArea {
                                                        anchors.fill: parent
                                                        cursorShape: Qt.PointingHandCursor
                                                        onClicked: msg.sourcesOpen = !msg.sourcesOpen
                                                    }
                                                }
                                                Repeater {
                                                    model: msg.sourcesOpen ? msg.sources : []
                                                    delegate: Column {
                                                        required property var modelData
                                                        width: botColumn.width
                                                        spacing: 2
                                                        Text {
                                                            width: parent.width
                                                            wrapMode: Text.Wrap
                                                            text: "[" + modelData.number + "] " + modelData.title
                                                            color: Theme.textSecondary
                                                            font.family: Theme.fontFamily
                                                            font.pixelSize: Theme.fsCaption
                                                        }
                                                        Text {
                                                            width: parent.width
                                                            wrapMode: Text.Wrap
                                                            textFormat: Text.PlainText
                                                            maximumLineCount: 4
                                                            elide: Text.ElideRight
                                                            text: modelData.excerpt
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
                            }
                        }
                    }

                    Item {
                        id: foot
                        y: parent.height - root.footH
                        width: parent.width
                        height: root.footH
                        Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }
                        Text {
                            x: 14
                            anchors.verticalCenter: parent.verticalCenter
                            width: parent.width - 28 - (stopBtn.visible ? stopBtn.width + 8 : 0)
                            elide: Text.ElideRight
                            text: root.busy
                                  ? qsTr("Answering…")
                                  : (root.ask && root.ask.modelRunning)
                                    ? qsTr("Local model: answers use the software documents and the open project")
                                    : qsTr("Local model not started: replies list matching documents only")
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                        Button {
                            id: stopBtn
                            objectName: "askStop"
                            visible: root.busy
                            anchors.right: parent.right
                            anchors.rightMargin: 10
                            anchors.verticalCenter: parent.verticalCenter
                            text: qsTr("Stop")
                            variant: "secondary"
                            size: "sm"
                            onClicked: root.ask.stop()
                        }
                    }
                }
            }
        }
    }
}
