import QtQuick
import Theme

// SplitButton (sheet section 1, .split): primary action + 44 px chevron that opens a Popover menu
// anchored below-right. The 1 px divider is rgba(255,255,255,.25). Each part hovers on its own.
Item {
    id: root

    property string text: ""
    property string icon: ""
    property var menuItems: []

    // Gallery hooks
    property bool forceHover: false
    property bool forceChevronHover: false
    // Menu row under the pointer (-1: none); the MenuHighlight block follows it.
    property int _highlighted: -1
    property bool forcePressed: false
    property bool forceFocus: false

    readonly property int chevronW: 44
    readonly property int controlHeight: 36
    readonly property bool menuOpened: menu.opened

    signal clicked()
    signal menuTriggered(int index)

    function openMenu() { if (enabled && !menu.opened) menu.open() }
    function closeMenu() { menu.close() }
    function toggleMenu() { if (menu.opened) menu.close(); else openMenu() }

    implicitWidth: mainRow.implicitWidth + 28 + chevronW + 1
    implicitHeight: controlHeight
    width: implicitWidth
    height: controlHeight
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.45

    Keys.onSpacePressed: { if (enabled) root.clicked() }
    Keys.onReturnPressed: { if (enabled) root.clicked() }
    Keys.onDownPressed: openMenu()
    Keys.onEscapePressed: menu.close()

    // Main part (B1 hover tint, fast; press scale 0.98 instant)
    Rectangle {
        id: mainBg
        x: 0
        y: 0
        width: root.width - root.chevronW - 1
        height: root.controlHeight
        radius: Theme.rMd
        color: mainHover.hovered || mainTap.pressed || root.forceHover || root.forcePressed ? Theme.primaryHover : Theme.primary
        Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

        HoverHandler {
            id: mainHover
            enabled: root.enabled
        }
        TapHandler {
            id: mainTap
            enabled: root.enabled
            onTapped: root.clicked()
        }
    }
    // Square the right edge of the main part so it joins the divider.
    Rectangle {
        x: mainBg.width - Theme.rMd
        y: 0
        width: Theme.rMd
        height: root.controlHeight
        color: mainBg.color
    }

    FocusRing {
        target: mainBg
        shown: root.activeFocus || root.forceFocus
        targetRadius: Theme.rMd
    }

    Row {
        id: mainRow
        x: (mainBg.width - width) / 2
        height: root.controlHeight
        spacing: 8

        Item {
            width: 16
            height: root.controlHeight
            visible: root.icon !== ""
            Icon {
                anchors.centerIn: parent
                name: root.icon
                size: 16
                color: Theme.textOnPrimary
            }
        }
        Text {
            visible: root.text !== ""
            height: root.controlHeight
            verticalAlignment: Text.AlignVCenter
            text: root.text
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsControl
            font.weight: Theme.weightSemibold
            color: Theme.textOnPrimary
        }
    }

    // Divider between the parts.
    Rectangle {
        x: root.width - root.chevronW - 1
        y: 0
        width: 1
        height: root.controlHeight
        color: Qt.rgba(1, 1, 1, 0.25)
    }

    // Chevron part (44 px). B1 hover tint, same colours as the main part.
    Rectangle {
        id: chevBg
        x: root.width - root.chevronW
        y: 0
        width: root.chevronW
        height: root.controlHeight
        radius: Theme.rMd
        color: chevHover.hovered || root.forceChevronHover || menu.opened ? Theme.primaryHover : Theme.primary
        Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

        HoverHandler {
            id: chevHover
            enabled: root.enabled
        }
        TapHandler {
            enabled: root.enabled
            onTapped: root.toggleMenu()
        }
        Icon {
            anchors.centerIn: parent
            name: "chev-down"
            size: 16
            color: Theme.textOnPrimary
        }
    }
    // Square the left edge of the chevron part.
    Rectangle {
        x: chevBg.x
        y: 0
        width: Theme.rMd
        height: root.controlHeight
        color: chevBg.color
    }

    Popover {
        id: menu
        parent: root
        align: "right"
        gap: 4
        width: Math.max(220, root.width)

        onClosed: root._highlighted = -1

        // One hover block behind the rows (M7): it slides from row to row and fades out when the
        // pointer leaves the list or the menu closes.
        MenuHighlight {
            objectName: "splitMenuHighlight"
            x: menuRows.x
            width: menuRows.width
            transform: Translate { y: menuRows.y }
            target: (menu.opened && root._highlighted >= 0 && root._highlighted < menuRepeater.count)
                    ? menuRepeater.itemAt(root._highlighted) : null
        }

        Column {
            id: menuRows
            width: parent.width
            spacing: 0  // no gaps: the hover block must not leave the list between rows

            HoverHandler {
                onHoveredChanged: if (!hovered) root._highlighted = -1
            }

            Repeater {
                id: menuRepeater
                model: root.menuItems
                delegate: Rectangle {
                    id: row
                    required property var modelData
                    required property int index

                    width: parent.width
                    height: 32
                    radius: Theme.rSm
                    color: "transparent"

                    HoverHandler {
                        onHoveredChanged: if (hovered && menu.opened) root._highlighted = row.index
                    }
                    TapHandler {
                        onTapped: {
                            menu.close()
                            root.menuTriggered(row.index)
                        }
                    }
                    Text {
                        anchors.left: parent.left
                        anchors.leftMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        text: row.modelData
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsControl
                        font.weight: Theme.weightRegular
                        color: Theme.textPrimary
                    }
                }
            }
        }
    }
}
