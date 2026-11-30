import QtQuick
import QtQuick.Controls.Basic
import Theme

// Modal dialog (E5): backdrop rgba(15,23,42,.35) fades in; the dialog scales 0.96 -> 1 and fades (page).
//   Dialog { id: del; title: "Delete 3 recordings?"; dialogWidth: 640
//            Text { text: "This cannot be undone." }                 // body slot
//            footerContent: [ Button {...}, Button {...} ]           // footer slot (buttons)
//            onAccepted: ...; onRejected: ... }
//   del.open(); del.accept(); del.close()  (close() without accept emits rejected)
// Esc closes (rejected). Clicks outside do not close.
Popup {
    id: root

    property string title: ""
    property int dialogWidth: 640
    // Body content (default slot).
    default property alias content: bodyCol.data
    // Footer buttons (footer slot).
    property alias footerContent: footerRow.data

    signal accepted()
    signal rejected()

    property bool _accepting: false

    // Confirm: emits accepted() and closes. Any other close (Esc, close()) emits rejected().
    function accept() {
        _accepting = true
        accepted()
        close()
    }

    parent: Overlay.overlay
    x: 0
    y: 0
    width: parent ? parent.width : 0
    height: parent ? parent.height : 0
    modal: true
    dim: false
    focus: true
    padding: 0
    closePolicy: Popup.CloseOnEscape
    background: Item {}

    onOpened: _accepting = false
    onClosed: {
        if (!_accepting) rejected()
        _accepting = false
    }

    // E5 open: backdrop fades, dialog scales 0.96 -> 1 and fades (page)
    enter: Transition {
        ParallelAnimation {
            NumberAnimation {
                target: scrim; property: "opacity"; from: 0; to: 1
                duration: Theme.motion.page; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
            NumberAnimation {
                target: panel; property: "opacity"; from: 0; to: 1
                duration: Theme.motion.page; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
            NumberAnimation {
                target: panel; property: "scale"; from: 0.96; to: 1
                duration: Theme.motion.page; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
        }
    }
    exit: Transition {
        ParallelAnimation {
            NumberAnimation {
                target: scrim; property: "opacity"; from: 1; to: 0
                duration: Theme.motion.fast; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
            }
            NumberAnimation {
                target: panel; property: "opacity"; from: 1; to: 0
                duration: Theme.motion.fast; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
            }
        }
    }

    contentItem: Item {
        id: canvas

        Rectangle {
            id: scrim
            anchors.fill: parent
            color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.35)
        }

        Rectangle {
            id: panel
            anchors.centerIn: parent
            width: root.dialogWidth
            height: col.height
            radius: Theme.rLg
            color: Theme.bgSurface
            clip: true

            Column {
                id: col
                width: parent.width

                Item {
                    width: col.width
                    height: 56
                    Text {
                        x: 24
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - 48
                        text: root.title
                        elide: Text.ElideRight
                        font.family: Theme.fontDisplay
                        font.pixelSize: Theme.fsCardTitle
                        font.weight: Theme.weightSemibold
                        color: Theme.textPrimary
                    }
                }

                Item {
                    width: col.width
                    height: bodyCol.height > 0 ? bodyCol.height + 40 : 0
                    Column {
                        id: bodyCol
                        x: 24
                        y: 20
                        width: col.width - 48
                        spacing: Theme.sp3
                    }
                }

                Item {
                    width: col.width
                    height: 58
                    Rectangle {
                        // clip does not follow the panel's rounded corners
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
                    Row {
                        id: footerRow
                        anchors.right: parent.right
                        anchors.rightMargin: 24
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: Theme.sp2
                    }
                }
            }
        }
    }
}
