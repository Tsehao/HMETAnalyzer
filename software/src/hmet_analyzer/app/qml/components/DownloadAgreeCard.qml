import QtQuick
import Theme

// Confirmation card under the terms step (draft: .agree). A box with a tick and wrapping text.
// `attention` marks a box that is still needed after "Agree" was pressed early: a primary ring
// around the card. Space and Enter toggle. It is a keyboard check box for assistive technology.
Rectangle {
    id: root

    property string text: ""
    property bool checked: false
    property bool attention: false

    // The check box, so the dialog can burst particles from it.
    readonly property alias boxItem: box

    signal toggled()

    function toggle() {
        root.toggled()
    }

    implicitWidth: 300
    implicitHeight: row.implicitHeight + 20
    width: parent ? parent.width : implicitWidth
    height: implicitHeight
    radius: Theme.rMd
    color: root.checked ? Theme.primarySubtle : (hover.hovered ? Theme.bgSubtle : Theme.bgSurface)
    border.width: 1
    border.color: root.checked || root.attention ? Theme.primary : Theme.borderDefault
    activeFocusOnTab: true
    Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

    // Needs-attention halo (draft: 0 0 0 2 px primaryBorder).
    Rectangle {
        visible: root.attention
        anchors.fill: parent
        anchors.margins: -3
        radius: root.radius + 3
        color: "transparent"
        border.width: 2
        border.color: Theme.primaryBorder
    }

    Accessible.role: Accessible.CheckBox
    Accessible.name: root.text
    Accessible.checkable: true
    Accessible.checked: root.checked
    Accessible.onPressAction: root.toggle()

    Keys.onSpacePressed: (event) => { root.toggle(); event.accepted = true }
    Keys.onReturnPressed: (event) => { root.toggle(); event.accepted = true }

    HoverHandler {
        id: hover
        cursorShape: Qt.PointingHandCursor
    }
    TapHandler { onTapped: root.toggle() }
    FocusRing {
        target: root
        shown: root.activeFocus
        targetRadius: root.radius
    }

    Row {
        id: row
        x: 12
        y: 10
        width: root.width - 24
        spacing: 10

        Rectangle {
            id: box
            width: 18
            height: 18
            radius: Theme.rXs
            y: 1
            color: root.checked ? Theme.primary : Theme.bgSurface
            border.width: 1.5
            border.color: root.checked ? Theme.primary : Theme.borderStrong
            Behavior on color { ColorAnimation { duration: Theme.motion.fast } }
            Behavior on border.color { ColorAnimation { duration: Theme.motion.fast } }

            CheckMark {
                anchors.fill: parent
                anchors.margins: 3
                color: Theme.textOnPrimary
                lineWidth: 2
                drawn: root.checked
            }
        }

        Text {
            width: row.width - box.width - row.spacing
            text: root.text
            wrapMode: Text.WordWrap
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
            font.weight: Font.Medium
            lineHeight: Theme.lhNormal
        }
    }
}
