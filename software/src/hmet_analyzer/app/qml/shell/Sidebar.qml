import QtQuick
import HmetItems
import Theme
import components

// Shell sidebar (UI_REDESIGN_PLAN section 3, mockup .sidebar): brand, project switcher,
// navigation tree (NavList) and the foot (Settings, Collapse).
// Root item of the sidebar QQuickWidget; `shell` is the ShellController context property.
Rectangle {
    id: root

    readonly property bool collapsed: shell.collapsed
    // Mockup padding: sp3 expanded, 10 px in the 64 px rail.
    readonly property int pad: collapsed ? 10 : Theme.sp3

    width: collapsed ? Theme.sidebarWCollapsed : Theme.sidebarW
    color: Theme.bgSurface

    // 1 px right border
    Rectangle {
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.right: parent.right
        width: 1
        color: Theme.borderDefault
    }

    // Brand header aligned with the 52 px TopBar height: typography + version pill when expanded,
    // real packaged HMET icon when collapsed (avoids duplicating the OS titlebar icon).
    Item {
        id: brand
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        height: Theme.topbarH

        // Collapsed rail (64 px): show the real packaged HMET icon cleanly centered.
        Image {
            id: collapsedMark
            visible: root.collapsed && shell.brandIconUrl !== ""
            anchors.centerIn: parent
            width: 24
            height: 24
            source: shell.brandIconUrl
            sourceSize: Qt.size(48, 48)
            fillMode: Image.PreserveAspectFit
            smooth: true
            mipmap: true
        }

        // Expanded rail (176 px): clean typographic header + version pill (no duplicate black box).
        Column {
            visible: !root.collapsed
            anchors.left: parent.left
            anchors.leftMargin: root.pad + 4
            anchors.right: parent.right
            anchors.rightMargin: root.pad
            anchors.verticalCenter: parent.verticalCenter
            spacing: 1

            Row {
                spacing: 6
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "HMET"
                    color: Theme.textPrimary
                    font.family: Theme.fontDisplay
                    font.pixelSize: 15
                    font.weight: Theme.weightBold
                    font.letterSpacing: 0.3
                }
                Rectangle {
                    visible: shell.appVersion !== ""
                    anchors.verticalCenter: parent.verticalCenter
                    height: 17
                    width: verText.implicitWidth + 10
                    radius: Theme.rXs
                    color: Theme.bgSubtle
                    border.width: 1
                    border.color: Theme.borderDefault
                    Text {
                        id: verText
                        anchors.centerIn: parent
                        text: shell.appVersion
                        color: Theme.textSecondary
                        font.family: Theme.fontMono
                        font.pixelSize: 10
                        font.weight: Theme.weightMedium
                        font.features: { "tnum": 1 }
                    }
                }
            }

            Text {
                text: "Analyzer"
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: 11
                font.weight: Theme.weightMedium
                font.letterSpacing: 0.2
            }
        }
    }

    // Project switcher card (mockup .project-switch). Click opens the project selection surface.
    Rectangle {
        id: switchCard
        z: switchHover.hovered ? 50 : 1
        anchors.top: brand.bottom
        anchors.topMargin: 4
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.leftMargin: root.pad
        anchors.rightMargin: root.pad
        height: root.collapsed ? 40 : 44
        radius: Theme.rMd
        color: root.collapsed ? "transparent" : Theme.bgSurface
        border.width: root.collapsed ? 0 : 1
        border.color: switchHover.hovered ? Theme.borderStrong : Theme.borderDefault

        HoverHandler {
            id: switchHover
            cursorShape: Qt.PointingHandCursor
        }
        TapHandler {
            onTapped: shell.openProjectSwitcher()
        }

        Rectangle {
            id: avatar
            width: 28
            height: 28
            radius: Theme.rSm
            color: Theme.primarySubtle
            anchors.verticalCenter: parent.verticalCenter
            x: 8
            Text {
                anchors.centerIn: parent
                text: shell.projectInitials
                color: Theme.primary
                font.family: Theme.fontFamily
                font.pixelSize: 12
                font.weight: Font.Bold
            }
        }

        Column {
            id: meta
            visible: !root.collapsed
            anchors.left: avatar.right
            anchors.leftMargin: 10
            anchors.right: chev.left
            anchors.rightMargin: 6
            anchors.verticalCenter: parent.verticalCenter
            Text {
                width: parent.width
                text: shell.projectName !== "" ? shell.projectName : shell.strings.noProject
                elide: Text.ElideRight
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsControl
                font.weight: Theme.weightSemibold
            }
            Text {
                width: parent.width
                text: shell.projectPath
                elide: Text.ElideMiddle
                color: Theme.textMuted
                font.family: Theme.fontMono
                font.pixelSize: 11
            }
        }

        Icon {
            id: chev
            visible: !root.collapsed
            anchors.right: parent.right
            anchors.rightMargin: 10
            anchors.verticalCenter: parent.verticalCenter
            name: "updown"
            size: 14
            color: Theme.textMuted
        }

        // Full project path on hover (both modes); the card itself only shows the name.
        Tooltip {
            target: switchCard
            text: shell.projectPath
            shown: switchHover.hovered && shell.projectPath !== ""
            clipBounds: root
            fitBounds: root
        }
    }

    // Navigation tree. The Flickable only scrolls when the tree is taller than the space left.
    Flickable {
        id: navFlick
        anchors.top: switchCard.bottom
        anchors.topMargin: Theme.sp1
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: foot.top
        anchors.bottomMargin: Theme.sp1
        clip: true
        contentWidth: nav.width
        contentHeight: nav.height
        boundsBehavior: Flickable.StopAtBounds

        NavList {
            id: nav
            model: shell.navModel
            currentKey: shell.currentKey
            collapsed: root.collapsed
            clipContainer: navFlick
            fitContainer: root
            onActivated: (key) => {
                shell.activateFromSidebar(key)
                // NavList writes currentKey itself on click, which drops the binding to the
                // controller. Restore it so the highlight follows the real destination.
                nav.currentKey = Qt.binding(function() { return shell.currentKey })
            }
        }
    }

    // Foot: Settings and Collapse (mockup .sidebar-foot).
    Column {
        id: foot
        anchors.bottom: parent.bottom
        anchors.bottomMargin: root.pad
        anchors.left: parent.left
        anchors.right: parent.right
        spacing: 2

        Rectangle {
            x: root.pad
            width: parent.width - 2 * root.pad
            height: 1
            color: Theme.borderDefault
        }
        Item {
            width: parent.width
            height: 6
        }
        SidebarFootItem {
            width: parent.width
            icon: "settings"
            label: shell.strings.settings
            collapsed: root.collapsed
            active: shell.currentKey === "settings"
            clipBounds: root
            fitBounds: root
            onClicked: shell.openSettings()
        }
        SidebarFootItem {
            width: parent.width
            icon: "collapse"
            label: shell.strings.collapse
            shortcut: "Ctrl B"
            collapsed: root.collapsed
            clipBounds: root
            fitBounds: root
            onClicked: shell.toggleCollapsed()
        }
    }

    GuideTarget { key: "shell.sidebar"; target: nav }
}
