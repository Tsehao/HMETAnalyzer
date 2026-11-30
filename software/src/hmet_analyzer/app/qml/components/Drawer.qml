import QtQuick
import QtQuick.Controls.Basic
import Theme

// Right side panel, 440 px, over the content (E4). The content behind does not move.
//   Drawer { id: settings; title: "Run settings"
//            Text { text: "body" }                      // body slot (scrolls)
//            footerContent: [ Button {...}, Button {...} ] }   // footer slot
//   settings.open(); settings.close(); settings.opened
// Built on a non-modal Popup parented to the window overlay; Esc closes.
Popup {
    id: root

    property string title: ""
    property int drawerWidth: 440
    // E4 default: a 24 px nudge plus fade. A wide panel can slide in from the window edge
    // instead (slideDistance: drawerWidth, slideDuration: Theme.motion.emphasis, fadeFrom: 1).
    property real slideDistance: 24
    property int slideDuration: Theme.motion.page
    property real fadeFrom: 0
    // Body content (default slot, scrolls).
    default property alias content: bodyCol.data
    // Footer buttons (footer slot).
    property alias footerContent: footerRow.data

    parent: Overlay.overlay
    // The popup itself is the 440 px panel at the right edge, so the content
    // behind stays clickable; the E4 slide is a Translate on the content item.
    x: parent ? parent.width - drawerWidth : 0
    y: 0
    width: drawerWidth
    height: parent ? parent.height : 0
    modal: false
    dim: false
    focus: true
    padding: 0
    closePolicy: Popup.CloseOnEscape
    background: Item {}

    // E4 open: slide from right 24 px + fade (page, decelerate)
    enter: Transition {
        ParallelAnimation {
            NumberAnimation {
                target: panel; property: "slide"; from: root.slideDistance; to: 0
                duration: Theme.dur(root.slideDuration); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
            NumberAnimation {
                target: panel; property: "opacity"; from: root.fadeFrom; to: 1
                duration: Theme.dur(Theme.motion.page); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
        }
    }
    // E4 close: accelerate, fast
    exit: Transition {
        ParallelAnimation {
            NumberAnimation {
                target: panel; property: "slide"; from: 0; to: root.slideDistance
                duration: Theme.dur(root.slideDistance > 24 ? Theme.motion.base : Theme.motion.fast)
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
            }
            NumberAnimation {
                target: panel; property: "opacity"; from: 1; to: root.fadeFrom
                duration: Theme.dur(Theme.motion.fast); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
            }
        }
    }

    contentItem: Item {
        id: panel
        property real slide: root.slideDistance
        transform: Translate { x: panel.slide }

        // Soft shadow to the left (Theme.shadowDialog colour), a 16 px horizontal fade.
        Rectangle {
            x: -16
            width: 16
            height: parent.height
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0.0; color: "transparent" }
                GradientStop { position: 1.0; color: Theme.shadowDialog.color }
            }
        }

        Rectangle {
            id: surface
            anchors.fill: parent
            color: Theme.bgSurface
            border.width: 1
            border.color: Theme.borderDefault
        }

        Item {
            id: head
            anchors.left: surface.left
            anchors.right: surface.right
            anchors.top: surface.top
            height: 56

            Text {
                anchors.left: parent.left
                anchors.leftMargin: 16
                anchors.right: closeBtn.left
                anchors.rightMargin: 8
                anchors.verticalCenter: parent.verticalCenter
                text: root.title
                elide: Text.ElideRight
                font.family: Theme.fontDisplay
                font.pixelSize: Theme.fsSection
                font.weight: Theme.weightSemibold
                color: Theme.textPrimary
            }
            IconButton {
                id: closeBtn
                anchors.right: parent.right
                anchors.rightMargin: 12
                anchors.verticalCenter: parent.verticalCenter
                icon: "x"
                tooltip: qsTr("Close")
                onClicked: root.close()
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Theme.borderDefault
            }
        }

        Flickable {
            id: flick
            anchors.left: surface.left
            anchors.right: surface.right
            anchors.top: head.bottom
            anchors.bottom: foot.top
            contentWidth: width
            contentHeight: bodyCol.height + 32
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            Column {
                id: bodyCol
                x: 16
                y: 16
                width: flick.width - 32
                spacing: Theme.sp4
            }
        }

        Item {
            id: foot
            anchors.left: surface.left
            anchors.right: surface.right
            anchors.bottom: surface.bottom
            height: footerRow.height > 0 ? 56 : 0
            visible: height > 0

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
                anchors.rightMargin: 16
                anchors.verticalCenter: parent.verticalCenter
                spacing: Theme.sp2
            }
        }
    }
}
