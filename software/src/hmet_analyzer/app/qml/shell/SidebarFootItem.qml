import QtQuick
import Theme
import components

// Sidebar foot row (Settings, Collapse; mockup .sidebar-foot .nav-item): 36 px, 18 px icon,
// optional kbd hint. Collapsed: icon only in a 44 px pill with a tooltip.
Item {
    id: root

    property string icon: ""
    property string label: ""
    property string shortcut: ""
    property bool collapsed: false
    property bool active: false
    property Item clipBounds: null
    property Item fitBounds: null
    signal clicked()

    readonly property bool hot: mouse.containsMouse
    readonly property real pillX: collapsed ? 10 : 8
    readonly property real pillW: collapsed ? 44 : Math.max(44, width - 16)

    z: root.hot ? 50 : (root.active ? 2 : 1)
    height: 36
    activeFocusOnTab: true
    Keys.onReturnPressed: root.clicked()
    Keys.onSpacePressed: root.clicked()

    MouseArea {
        id: mouse
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.clicked()
    }

    Rectangle {
        id: pill
        x: root.pillX
        y: 0
        width: root.pillW
        height: 36
        radius: Theme.rMd
        color: root.active ? Theme.primarySubtle : (root.hot ? Theme.bgHover : Theme.bgSurface)
    }

    FocusRing {
        target: pill
        shown: root.activeFocus
        targetRadius: Theme.rMd
    }

    Icon {
        x: root.pillX + (root.collapsed ? (root.pillW - width) / 2 : 10)
        anchors.verticalCenter: parent.verticalCenter
        name: root.icon
        size: 18
        color: root.active ? Theme.primary : (root.hot ? Theme.textPrimary : Theme.textSecondary)
    }

    Text {
        visible: !root.collapsed
        x: root.pillX + 38
        width: Math.max(0, (kbd.visible ? kbd.x - 6 : root.pillX + root.pillW - 8) - x)
        elide: Text.ElideRight
        anchors.verticalCenter: parent.verticalCenter
        text: root.label
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsBody
        font.weight: root.active ? Theme.weightSemibold : Theme.weightMedium
        color: root.active ? Theme.primary : (root.hot ? Theme.textPrimary : Theme.textSecondary)
    }

    Rectangle {
        id: kbd
        visible: !root.collapsed && root.shortcut !== ""
        anchors.right: pill.right
        anchors.rightMargin: 8
        anchors.verticalCenter: parent.verticalCenter
        width: kbdText.implicitWidth + 8
        height: 18
        radius: Theme.rXs
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.borderDefault
        Text {
            id: kbdText
            anchors.centerIn: parent
            text: root.shortcut
            font.family: Theme.fontMono
            font.pixelSize: 10
            font.weight: Theme.weightMedium
            color: Theme.textMuted
        }
    }

    Tooltip {
        target: pill
        text: root.label
        shown: root.collapsed && root.hot
        clipBounds: root.clipBounds
        fitBounds: root.fitBounds
    }
}
