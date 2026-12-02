import QtQuick
import Theme

// Confirms removing a factor or level that saved work still uses (Epoch pages).
// `prompt` is the view-model's removalPrompt: { title, lines: [..], confirmText }.
// It opens by itself when a prompt arrives; confirmed() / cancelled() answer it.
//   DesignRemovalDialog { prompt: vm.removalPrompt
//                         onConfirmed: vm.confirmDesignRemoval(); onCancelled: vm.cancelDesignRemoval() }
Dialog {
    id: root

    property var prompt: ({})
    readonly property bool hasPrompt: !!prompt && (prompt.title || "") !== ""
    signal confirmed()
    signal cancelled()

    title: hasPrompt ? prompt.title : ""
    dialogWidth: 480

    onHasPromptChanged: if (hasPrompt && !opened) open()
    onAccepted: root.confirmed()
    onRejected: root.cancelled()

    Text {
        width: parent.width
        wrapMode: Text.WordWrap
        text: qsTr("Removing it also releases what uses it:")
        color: Theme.textSecondary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsBody
        lineHeight: Theme.lhNormal
    }
    Column {
        width: parent.width
        spacing: Theme.sp1
        Repeater {
            model: root.hasPrompt ? (root.prompt.lines || []) : []
            delegate: Row {
                required property string modelData
                width: parent.width
                spacing: Theme.sp2
                Rectangle {
                    y: 8
                    width: 5
                    height: 5
                    radius: 2.5
                    color: Theme.danger
                }
                Text {
                    width: parent.width - 5 - Theme.sp2
                    wrapMode: Text.WordWrap
                    text: modelData
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    lineHeight: Theme.lhNormal
                }
            }
        }
    }

    footerContent: [
        Button {
            text: qsTr("Cancel")
            variant: "secondary"
            size: "sm"
            onClicked: root.close()
        },
        Button {
            objectName: "designRemovalConfirm"
            text: root.hasPrompt ? root.prompt.confirmText : ""
            variant: "danger"
            size: "sm"
            onClicked: root.accept()
        }
    ]
}
