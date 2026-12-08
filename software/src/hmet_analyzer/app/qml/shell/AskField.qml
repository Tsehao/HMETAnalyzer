import QtQuick
import Theme
import components

// Top-bar AI ask field (AI assist on). Typing and Enter sends the question and opens the
// bubble (AskBubble.qml, hosted by ShellView in its own widget). With a conversation, a click
// re-opens the bubble with the whole conversation. While the bubble is shown this field is
// hidden: the bubble draws its own field row in the same place and grows out of it.
// `shell` is the ShellController context property; `shell.ask` is the AskViewModel.
Rectangle {
    id: root
    objectName: "askField"

    readonly property var ask: shell.ask
    readonly property bool hasChat: root.ask !== null && root.ask.count > 0
    readonly property bool hot: hover.hovered || input.activeFocus

    width: 340
    height: 34
    radius: height / 2
    color: input.activeFocus ? Theme.bgSurface : Theme.bgSubtle
    border.width: 1
    border.color: input.activeFocus ? Theme.borderStrong : (hover.hovered ? Theme.borderDefault : "transparent")
    opacity: shell.askShown ? 0 : 1
    Behavior on color { ColorAnimation { duration: Theme.motion.fast } }
    Behavior on border.color { ColorAnimation { duration: Theme.motion.fast } }

    function focusInput() {
        input.forceActiveFocus()
    }

    // The bubble landed back in the field: a small pop (none with reduced motion).
    Connections {
        target: shell
        function onAskShownChanged() {
            if (!shell.askShown && Theme.move(Theme.motion.base) > 0)
                pop.restart()
        }
    }
    transform: Scale {
        id: popScale
        origin.x: root.width / 2
        origin.y: root.height / 2
        xScale: root._pop
        yScale: root._pop
    }
    property real _pop: 1
    SequentialAnimation {
        id: pop
        NumberAnimation {
            target: root; property: "_pop"; to: 1.035
            duration: Theme.motion.base / 2
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
        }
        NumberAnimation {
            target: root; property: "_pop"; to: 1
            duration: Theme.motion.base / 2
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
    }

    HoverHandler { id: hover; cursorShape: Qt.IBeamCursor }
    // With a conversation, a press anywhere on the field opens the bubble instead of editing here.
    TapHandler {
        enabled: root.hasChat
        gesturePolicy: TapHandler.WithinBounds
        grabPermissions: PointerHandler.TakeOverForbidden
        onPressedChanged: if (pressed) shell.openAsk()
    }

    AiStar {
        id: star
        x: 10
        anchors.verticalCenter: parent.verticalCenter
        size: 18
    }

    TextInput {
        id: input
        objectName: "askFieldInput"
        x: star.x + star.width + 8
        anchors.verticalCenter: parent.verticalCenter
        width: kbd.x - x - (dot.visible ? 16 : 8)
        enabled: !root.hasChat
        clip: true
        color: Theme.textPrimary
        selectionColor: Theme.primaryBorder
        selectedTextColor: Theme.textPrimary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsControl
        Accessible.role: Accessible.EditableText
        Accessible.name: qsTr("Ask HMET")
        Keys.onReturnPressed: root._send()
        Keys.onEnterPressed: root._send()
        Keys.onEscapePressed: input.focus = false

        Text {
            anchors.verticalCenter: parent.verticalCenter
            visible: input.text === ""
            text: root.hasChat ? qsTr("Continue the conversation…") : qsTr("Ask HMET…")
            color: Theme.textMuted
            elide: Text.ElideRight
            width: parent.width
            font: input.font
        }
    }

    function _send() {
        if (root.ask === null || input.text.trim() === "")
            return
        if (root.ask.submit(input.text)) {
            input.text = ""
            shell.openAsk()
        }
    }

    // A conversation is waiting: shown when the bubble is closed.
    Rectangle {
        id: dot
        objectName: "askFieldChatDot"
        visible: root.hasChat
        anchors.right: kbd.left
        anchors.rightMargin: 8
        anchors.verticalCenter: parent.verticalCenter
        width: 6
        height: 6
        radius: 3
        color: "#4F7BF7"
    }

    Rectangle {
        id: kbd
        anchors.right: parent.right
        anchors.rightMargin: 10
        anchors.verticalCenter: parent.verticalCenter
        width: kbdText.implicitWidth + 10
        height: 18
        radius: Theme.rXs
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.borderDefault
        Text {
            id: kbdText
            anchors.centerIn: parent
            text: "Ctrl K"
            font.family: Theme.fontMono
            font.pixelSize: 11
            font.weight: Theme.weightSemibold
            color: Theme.textMuted
        }
    }
}
