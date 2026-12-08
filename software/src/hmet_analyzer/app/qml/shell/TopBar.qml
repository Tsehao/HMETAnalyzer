import QtQuick
import Theme
import components

// Shell top bar (UI_REDESIGN_PLAN section 4, mockup .topbar, 52 px): breadcrumb, status notice,
// command-palette entry and the task-centre button.
// Root item of the top-bar QQuickWidget; `shell` is the ShellController context property.
Rectangle {
    id: root

    height: Theme.topbarH
    color: Theme.bgSurface

    // 1 px bottom border
    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 1
        color: Theme.borderDefault
    }

    // Breadcrumb: group › parent › child, last crumb in primary 600.
    Row {
        id: crumbs
        anchors.left: parent.left
        anchors.leftMargin: Theme.sp6
        anchors.verticalCenter: parent.verticalCenter
        spacing: 6

        Repeater {
            model: shell.breadcrumb
            delegate: Row {
                id: crumb
                required property int index
                required property string modelData
                readonly property bool isLast: index === shell.breadcrumb.length - 1
                spacing: 6

                Text {
                    text: crumb.modelData
                    color: crumb.isLast ? Theme.textPrimary : Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsControl
                    font.weight: crumb.isLast ? Theme.weightSemibold : Theme.weightMedium
                }
                Text {
                    visible: !crumb.isLast
                    text: "/"
                    color: Theme.borderStrong
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsControl
                }
            }
        }
    }

    // Right cluster: notice, search entry, task centre.
    Row {
        anchors.right: parent.right
        anchors.rightMargin: Theme.sp6
        anchors.verticalCenter: parent.verticalCenter
        spacing: Theme.sp4

        // Status notice (shell.notify), replaced by the next message, cleared after 4 s.
        Rectangle {
            id: notice
            visible: shell.notice !== ""
            anchors.verticalCenter: parent.verticalCenter
            height: 28
            width: noticeRow.implicitWidth + 20
            radius: Theme.rMd
            color: Theme.bgSurface
            border.width: 1
            border.color: Theme.borderDefault
            Row {
                id: noticeRow
                anchors.centerIn: parent
                spacing: 6
                Icon {
                    visible: shell.noticeTone === "error"
                    anchors.verticalCenter: parent.verticalCenter
                    name: "alert"
                    size: 13
                    color: Theme.danger
                }
                Text {
                    id: noticeText
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.min(implicitWidth, 420)
                    text: shell.notice
                    elide: Text.ElideRight
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsLabel
                    font.weight: Font.Medium
                }
            }
        }

        // Export current results (Events / Sync / AOI Review / Epoch). MainWindow decides
        // availability; the tooltip names what is exported or why nothing can be.
        Rectangle {
            id: exportBtn
            visible: shell.exportVisible
            anchors.verticalCenter: parent.verticalCenter
            height: 34
            width: exportRow.width + 2 * 12
            radius: Theme.rMd
            opacity: shell.exportEnabled ? 1.0 : 0.55
            border.width: 1
            border.color: (exportHover.hovered && shell.exportEnabled) ? Theme.borderStrong : Theme.borderDefault
            color: (exportHover.hovered && shell.exportEnabled) ? Theme.bgHover : Theme.bgSurface
            Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

            activeFocusOnTab: shell.exportEnabled
            Accessible.role: Accessible.Button
            Accessible.name: shell.strings.exportCurrentResults || ""
            Accessible.description: shell.exportHint
            Keys.onSpacePressed: shell.requestExportCurrentResults()
            Keys.onReturnPressed: shell.requestExportCurrentResults()

            HoverHandler {
                id: exportHover
                cursorShape: shell.exportEnabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                onHoveredChanged: hovered ? root.showExportHint(exportBtn) : shell.hideExportHint()
            }
            // The hint may change while hovered (task finished, version published).
            Connections {
                target: shell
                function onExportStateChanged() {
                    if (exportHover.hovered)
                        root.showExportHint(exportBtn)
                }
            }
            TapHandler {
                enabled: shell.exportEnabled
                onTapped: shell.requestExportCurrentResults()
            }
            FocusRing {
                target: exportBtn
                shown: exportBtn.activeFocus
                targetRadius: Theme.rMd
            }

            Row {
                id: exportRow
                anchors.centerIn: parent
                spacing: 8
                Icon {
                    anchors.verticalCenter: parent.verticalCenter
                    name: "export"
                    size: 14
                    color: Theme.textSecondary
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: shell.strings.exportCurrentResults || ""
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsControl
                    font.weight: Theme.weightMedium
                }
            }
        }

        // AI assist on: the AI ask field (AskField.qml). Off: the plain search field, as before.
        // Only one of them exists at a time.
        Loader {
            id: searchSlot
            objectName: "searchSlot"
            anchors.verticalCenter: parent.verticalCenter
            sourceComponent: shell.aiEnabled ? askFieldComponent : plainSearchComponent
        }

        // Task centre button (mockup .task-center). Opens the popup panel hosted by ShellView.
        Rectangle {
            id: taskBtn
            objectName: "taskCentreButton"
            anchors.verticalCenter: parent.verticalCenter
            height: 34
            width: taskRow.width + 2 * 12
            radius: Theme.rMd
            border.width: 1
            border.color: (taskHover.hovered || shell.taskCentreOpen) ? Theme.borderStrong : Theme.borderDefault
            color: (taskHover.hovered || shell.taskCentreOpen) ? Theme.bgHover : Theme.bgSurface
            Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

            activeFocusOnTab: true
            Keys.onSpacePressed: root.toggleTasks(taskBtn)
            Keys.onReturnPressed: root.toggleTasks(taskBtn)

            HoverHandler {
                id: taskHover
                cursorShape: Qt.PointingHandCursor
            }
            TapHandler {
                onTapped: root.toggleTasks(taskBtn)
            }
            FocusRing {
                target: taskBtn
                shown: taskBtn.activeFocus
                targetRadius: Theme.rMd
            }

            Row {
                id: taskRow
                anchors.centerIn: parent
                spacing: 8
                StatusDot {
                    anchors.verticalCenter: parent.verticalCenter
                    // A failed batch download (nothing active) shows the error dot.
                    status: shell.taskAlert ? "error" : (shell.taskCount > 0 ? "running" : "none")
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: shell.strings.taskCount
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsControl
                    font.weight: Theme.weightMedium
                    font.features: { "tnum": 1 }
                }
                Icon {
                    anchors.verticalCenter: parent.verticalCenter
                    name: "chev-down"
                    size: 14
                    color: Theme.textSecondary
                    rotation: shell.taskCentreOpen ? 180 : 0
                    Behavior on rotation {
                        NumberAnimation {
                            duration: Theme.dur(Theme.motion.base)
                            easing.type: Easing.Bezier
                            easing.bezierCurve: Theme.easing.standard
                        }
                    }
                }
            }
        }
    }

    function showExportHint(item) {
        const p = item.mapToItem(null, 0, 0)
        shell.showExportHint(p.x, p.y, item.width, item.height)
    }

    // Report the button's rectangle in this widget's coordinates; the controller anchors the popup.
    function toggleTasks(item) {
        const p = item.mapToItem(null, 0, 0)
        shell.toggleTaskCentre(p.x, p.y, item.width, item.height)
    }

    // Ctrl K with AI assist on and no conversation yet (ShellView): put the caret in the ask field.
    function focusAsk() {
        if (searchSlot.item && searchSlot.item.focusInput)
            searchSlot.item.focusInput()
    }

    Component {
        id: askFieldComponent
        AskField {}
    }

    // Command-palette entry (Ctrl K). Visual only in Q3: the palette itself is not built yet.
    // TODO(Q-palette): wire to the command palette and Ctrl K shortcut.
    Component {
        id: plainSearchComponent
        Rectangle {
            id: search
            objectName: "plainSearchField"
            width: 280
            height: 34
            radius: Theme.rMd
            color: Theme.bgSubtle

            Icon {
                x: 10
                anchors.verticalCenter: parent.verticalCenter
                name: "search"
                size: 14
                color: Theme.textMuted
            }
            Text {
                x: 32
                anchors.verticalCenter: parent.verticalCenter
                width: search.width - 32 - kbdSearch.width - 18
                text: shell.strings.search
                elide: Text.ElideRight
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsControl
            }
            Rectangle {
                id: kbdSearch
                anchors.right: parent.right
                anchors.rightMargin: 10
                anchors.verticalCenter: parent.verticalCenter
                width: kbdSearchText.implicitWidth + 10
                height: 18
                radius: Theme.rXs
                color: Theme.bgSurface
                border.width: 1
                border.color: Theme.borderDefault
                Text {
                    id: kbdSearchText
                    anchors.centerIn: parent
                    text: "Ctrl K"
                    font.family: Theme.fontMono
                    font.pixelSize: 11
                    font.weight: Theme.weightSemibold
                    color: Theme.textMuted
                }
            }
        }
    }
}
