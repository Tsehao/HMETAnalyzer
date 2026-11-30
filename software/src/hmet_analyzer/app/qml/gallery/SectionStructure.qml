import QtQuick
import Theme
import components

// Gallery section "structure" (Q2 batch B): sheet sections 3 Navigation, 4 Containers, 7 Feedback,
// plus skeleton and empty state. Forced states are used where pointer or key input cannot be captured.
Column {
    id: section
    width: parent ? parent.width : 1200
    spacing: Theme.sp6

    // ---- shared sample data -------------------------------------------------------------------
    readonly property var navModel: [
        { type: "group", text: "Project" },
        { type: "item", key: "recordings", text: "Recordings", icon: "film", status: "done" },
        { type: "item", key: "run", text: "Run monitor", icon: "target", status: "running" },
        { type: "group", text: "Analysis" },
        { type: "item", key: "analysis", text: "Analysis", icon: "sync",
          children: [
              { key: "rec2", text: "Recordings", status: "done" },
              { key: "aoi", text: "AOI define", status: "attention", count: 2 },
              { key: "mon", text: "Run monitor" }
          ] },
        { type: "item", key: "export", text: "Export", icon: "export", status: "error" },
        { type: "item", key: "settings", text: "Settings", icon: "settings" }
    ]
    readonly property var statusModel: [
        { type: "item", key: "s-none", text: "none · Sync", icon: "sync", status: "none" },
        { type: "item", key: "s-ready", text: "ready · Events", icon: "clock", status: "ready" },
        { type: "item", key: "s-running", text: "running · Run monitor", icon: "target", status: "running" },
        { type: "item", key: "s-done", text: "done · Import", icon: "import", status: "done" },
        { type: "item", key: "s-attention", text: "attention · AOI define", icon: "flag", status: "attention", count: 2 },
        { type: "item", key: "s-error", text: "error · Export", icon: "export", status: "error" }
    ]
    readonly property var leafKeys: ["recordings", "run", "rec2", "aoi", "mon", "export", "settings"]

    property string navKey: "aoi"
    property bool skelLoaded: false
    property bool pageB: false

    function nextNavKey() {
        const i = leafKeys.indexOf(navKey)
        return leafKeys[(i + 1) % leafKeys.length]
    }

    // ---- helpers ----------------------------------------------------------------------------
    // Sub-heading inside a section.
    component SubHead: Text {
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsLabel
        font.weight: Font.DemiBold
        color: Theme.textSecondary
    }
    // Caption under a sample.
    component Cap: Text {
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsCaption
        font.weight: Font.Medium
        color: Theme.textMuted
    }
    // Sample with a caption below it.
    component Cell: Column {
        id: cell
        property string caption: ""
        default property alias content: slot.data
        spacing: Theme.sp2
        data: [
            Item {
                id: slot
                width: childrenRect.width
                height: childrenRect.height
            },
            Cap {
                width: slot.width
                wrapMode: Text.WordWrap
                text: cell.caption
            }
        ]
    }
    // Plain frame used as a stage for overlays and demos.
    component Stage: Rectangle {
        id: stage
        default property alias content: stageSlot.data
        color: Theme.bgCanvas
        border.width: 1
        border.color: Theme.borderDefault
        radius: Theme.rLg
        data: [ Item { id: stageSlot; anchors.fill: parent } ]
    }
    // Pagination button (sheet .pg)
    component PageBtn: Rectangle {
        id: pg
        property string label: ""
        property string iconName: ""
        property bool on: false
        property bool hot: false
        signal picked()
        width: 32
        height: 32
        radius: Theme.rSm
        color: on ? Theme.primarySubtle : (hot ? Theme.bgHover : "transparent")
        border.width: 1
        border.color: on ? Theme.primaryBorder : "transparent"
        Text {
            anchors.centerIn: parent
            visible: pg.iconName === ""
            text: pg.label
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
            color: pg.on ? Theme.primary : (pg.hot ? Theme.textPrimary : Theme.textSecondary)
        }
        Icon {
            anchors.centerIn: parent
            visible: pg.iconName !== ""
            name: pg.iconName
            size: 16
            color: Theme.textSecondary
        }
        MouseArea {
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            onClicked: pg.picked()
        }
    }

    // ---- overlays (parented to the window overlay, declared once) --------------------------------
    Drawer {
        id: runDrawer
        title: "Run settings · SYNC-4"
        Column {
            width: parent ? parent.width : 0
            spacing: Theme.sp3
            SubHead { text: "Tracker" }
            Cap { text: "Cutie · GPU" }
            SubHead { text: "Performance mode" }
            Cap { text: "Balanced" }
            Cap {
                width: parent.width
                wrapMode: Text.WordWrap
                text: "Drawer body scrolls; the content behind does not move."
            }
        }
        footerContent: [
            Button { text: qsTr("Cancel"); variant: "secondary"; onClicked: runDrawer.close() },
            Button { text: qsTr("Save settings"); variant: "primary"; onClicked: runDrawer.close() }
        ]
    }

    Dialog {
        id: deleteDialog
        title: qsTr("Delete 3 recordings?")
        dialogWidth: 640
        onAccepted: toastsMain.show("success", qsTr("Recordings deleted"), qsTr("SYNC-4, sub1 and sub2 removed"))
        Cap {
            width: parent.width
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fsLabel
            color: Theme.textSecondary
            text: qsTr("This removes gaze data and AOI masks for SYNC-4, sub1 and sub2. This cannot be undone.")
        }
        footerContent: [
            Button { text: qsTr("Cancel"); variant: "secondary"; onClicked: deleteDialog.close() },
            Button { text: qsTr("Delete"); variant: "danger"; icon: "trash"; onClicked: deleteDialog.accept() }
        ]
    }

    // ================================ 3 · Navigation ================================
    Card {
        width: parent.width
        title: "3 · Navigation"

        Column {
            width: parent.width
            spacing: Theme.sp4

            SubHead { text: "Expandable parent, active child, status dots" }
            Row {
                spacing: Theme.sp6
                Cell {
                    caption: "expanded parent · active child (2 px bar + primarySubtle) · status dots · count badge"
                    Rectangle {
                        width: navExpanded.width + 2
                        height: navExpanded.height + 16
                        radius: Theme.rLg
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault
                        NavList {
                            id: navExpanded
                            x: 1
                            y: 8
                            model: section.navModel
                            currentKey: section.navKey
                            onActivated: (key) => section.navKey = key
                        }
                    }
                }
                Cell {
                    caption: "collapsed 64 px icon rail · tooltip on hover · highlights parent of active child"
                    Rectangle {
                        width: navRail.width + 2
                        height: navRail.height + 16
                        radius: Theme.rLg
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault
                        NavList {
                            id: navRail
                            x: 1
                            y: 8
                            collapsed: true
                            model: section.navModel
                            currentKey: section.navKey
                            onActivated: (key) => section.navKey = key
                        }
                    }
                }
                Cell {
                    caption: "status dot states on items (none · ready · running · done · attention + count · error)"
                    Rectangle {
                        width: navStatus.width + 2
                        height: navStatus.height + 16
                        radius: Theme.rLg
                        color: Theme.bgSurface
                        border.width: 1
                        border.color: Theme.borderDefault
                        NavList {
                            id: navStatus
                            x: 1
                            y: 8
                            model: section.statusModel
                            currentKey: "s-running"
                        }
                    }
                }
            }

            Row {
                spacing: Theme.sp3
                Button {
                    text: qsTr("Next nav item (A1)")
                    icon: "chev-right"
                    variant: "secondary"
                    size: "sm"
                    onClicked: section.navKey = section.nextNavKey()
                }
                Cap {
                    anchors.verticalCenter: parent.verticalCenter
                    text: qsTr("current key: ") + section.navKey
                }
            }

            SubHead { text: "Breadcrumb" }
            Row {
                spacing: 6
                Text { text: qsTr("Analysis"); font.pixelSize: Theme.fsLabel; font.weight: Font.Medium; color: Theme.textMuted; font.family: Theme.fontFamily }
                Text { text: "›"; font.pixelSize: Theme.fsLabel; color: Theme.borderStrong; font.family: Theme.fontFamily }
                Text { text: qsTr("AOI"); font.pixelSize: Theme.fsLabel; font.weight: Font.Medium; color: Theme.textMuted; font.family: Theme.fontFamily }
                Text { text: "›"; font.pixelSize: Theme.fsLabel; color: Theme.borderStrong; font.family: Theme.fontFamily }
                Text { text: qsTr("Review"); font.pixelSize: Theme.fsLabel; font.weight: Font.DemiBold; color: Theme.textPrimary; font.family: Theme.fontFamily }
            }

            SubHead { text: "Underline tabs (A6 sliding underline)" }
            Tabs {
                model: ["Overview", "Recordings", "AOI define", { text: "Export", disabled: true }, { text: "Runs", count: 3 }]
                currentIndex: 1
            }
            Cap { text: qsTr("Overview · Recordings (current) · AOI define · Export (disabled) · Runs with count") }

            SubHead { text: "Pagination" }
            Row {
                id: pager
                property int page: 2
                spacing: 4
                PageBtn { iconName: "chev-left"; onPicked: pager.page = Math.max(1, pager.page - 1) }
                Repeater {
                    model: 3
                    PageBtn {
                        required property int index
                        label: String(index + 1)
                        on: pager.page === index + 1
                        onPicked: pager.page = index + 1
                    }
                }
                PageBtn { iconName: "chev-right"; onPicked: pager.page = Math.min(3, pager.page + 1) }
            }
        }
    }

    // ================================ 4 · Containers ================================
    Card {
        width: parent.width
        title: "4 · Containers"

        Column {
            width: parent.width
            spacing: Theme.sp4

            SubHead { text: "Card with header and actions slot" }
            Row {
                spacing: Theme.sp4
                Card {
                    width: 480
                    title: qsTr("Recordings")
                    count: "3"
                    actions: [
                        IconButton { icon: "filter"; tooltip: qsTr("Filter") },
                        Button { text: qsTr("Add"); icon: "plus"; variant: "secondary"; size: "sm" }
                    ]
                    Text {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        color: Theme.textSecondary
                        text: qsTr("Card body: 1 px border, no shadow. Actions slot holds icon buttons and a small button.")
                    }
                }
                Card {
                    width: 480
                    title: qsTr("Run · header text link")
                    actions: [
                        Text {
                            text: qsTr("View log")
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Font.DemiBold
                            color: Theme.primary
                        }
                    ]
                    Text {
                        width: parent.width
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        color: Theme.textSecondary
                        text: qsTr("Header variant with a text link action.")
                    }
                }
            }

            SubHead { text: "Collapsible section (B7)" }
            Row {
                spacing: Theme.sp4
                Rectangle {
                    width: 360
                    height: advCollapsed.height + 16
                    radius: Theme.rMd
                    border.width: 1
                    border.color: Theme.borderDefault
                    color: Theme.bgSurface
                    CollapsibleSection {
                        id: advCollapsed
                        x: 12
                        y: 0
                        width: 336
                        title: qsTr("Advanced")
                        hint: qsTr("3 hidden")
                    }
                }
                Rectangle {
                    width: 360
                    height: advHover.height + 16
                    radius: Theme.rMd
                    border.width: 1
                    border.color: Theme.borderDefault
                    color: Theme.bgSurface
                    CollapsibleSection {
                        id: advHover
                        x: 12
                        y: 0
                        width: 336
                        title: qsTr("Advanced · hover")
                        hint: qsTr("3 hidden")
                        forceHover: true
                    }
                }
                Rectangle {
                    width: 360
                    height: advOpen.height + 16
                    radius: Theme.rMd
                    border.width: 1
                    border.color: Theme.borderDefault
                    color: Theme.bgSurface
                    CollapsibleSection {
                        id: advOpen
                        x: 12
                        y: 0
                        width: 336
                        title: qsTr("Advanced")
                        hint: qsTr("expanded")
                        expanded: true
                        Row {
                            spacing: Theme.sp3
                            Cap { anchors.verticalCenter: parent.verticalCenter; text: qsTr("Internal resolution") }
                            Cap { anchors.verticalCenter: parent.verticalCenter; text: "480" }
                        }
                        Row {
                            spacing: Theme.sp3
                            Cap { anchors.verticalCenter: parent.verticalCenter; text: qsTr("Keep memory frames") }
                            Switch { checked: true }
                        }
                    }
                }
            }
            Cap { text: qsTr("collapsed · collapsed + hover · expanded (click the header to toggle; the body reveals in height)") }

            SubHead { text: "Drawer (E4) and dialog (E5) triggers" }
            Row {
                spacing: Theme.sp3
                Button { text: qsTr("Open drawer"); icon: "sliders"; variant: "secondary"; onClicked: runDrawer.open() }
                Button { text: qsTr("Open dialog"); icon: "trash"; variant: "danger"; onClicked: deleteDialog.open() }
            }
            Cap { text: qsTr("Drawer: Esc closes, content behind stays put. Dialog: modal, Esc or Cancel closes, Delete confirms.") }
        }
    }

    // ================================ 7 · Feedback ================================
    Card {
        width: parent.width
        title: "7 · Feedback"

        Column {
            width: parent.width
            spacing: Theme.sp4

            SubHead { text: "Toast (D12): trigger each tone, newest on top, max 4, auto-hides after 4 s unless hovered" }
            Stage {
                width: parent.width
                height: 240
                Row {
                    x: 16
                    y: 16
                    spacing: Theme.sp2
                    Button { text: qsTr("Success"); icon: "check-circle"; variant: "secondary"; size: "sm"
                        onClicked: toastsMain.show("success", qsTr("Mapping finished"), qsTr("SYNC-4 · 3 AOIs written")) }
                    Button { text: qsTr("Error"); icon: "alert"; variant: "secondary"; size: "sm"
                        onClicked: toastsMain.show("error", qsTr("Export failed"), qsTr("Disk full in results folder")) }
                    Button { text: qsTr("Info"); icon: "info"; variant: "secondary"; size: "sm"
                        onClicked: toastsMain.show("info", qsTr("Model cached"), qsTr("Cutie loaded for GPU runs")) }
                }
                ToastHost {
                    id: toastsMain
                    anchors.top: parent.top
                    anchors.right: parent.right
                    anchors.margins: Theme.sp4
                }
            }

            SubHead { text: "Toast cards (static)" }
            Flow {
                width: parent.width
                spacing: Theme.sp4
                Toast { tone: "success"; title: qsTr("Mapping finished"); text: qsTr("SYNC-4 · 3 AOIs written") }
                Toast { tone: "error"; title: qsTr("Export failed"); text: qsTr("Disk full in results folder") }
                Toast { tone: "info"; title: qsTr("Model cached"); text: qsTr("Cutie loaded for GPU runs") }
            }

            SubHead { text: "Inline alerts" }
            Column {
                width: Math.min(parent.width, 720)
                spacing: Theme.sp2
                InlineAlert { width: parent.width; tone: "info"; title: qsTr("Preflight is optional"); text: qsTr("You can start a run without it.") }
                InlineAlert { width: parent.width; tone: "success"; title: qsTr("Export complete"); text: qsTr("SYNC-4 CSV written to results.") }
                InlineAlert { width: parent.width; tone: "warning"; title: qsTr("Low mask confidence"); text: qsTr("sub2 · AOI \"monitor\" on frames 120–148.") }
                InlineAlert { width: parent.width; tone: "danger"; title: qsTr("Gaze file unreadable"); text: qsTr("sub3 · missing timestamp column.") }
                InlineAlert {
                    width: parent.width
                    tone: "warning"
                    title: qsTr("Results are stale.")
                    text: qsTr("AOI \"Poster\" changed after this run, so the mapping no longer matches.")
                    actionText: qsTr("Re-run")
                    onActionTriggered: toastsMain.show("info", qsTr("Re-run queued"), qsTr("SYNC-4 · mapping"))
                }
            }

            SubHead { text: "Skeleton (A8) and loaded crossfade" }
            Row {
                spacing: Theme.sp4
                Card {
                    width: 240
                    title: qsTr("AOI hits")
                    Column {
                        width: parent.width
                        spacing: Theme.sp2
                        Skeleton { width: parent.width * 0.55; height: 28; loaded: section.skelLoaded
                            Text { text: "1 284"; font.family: Theme.fontFamily; font.pixelSize: Theme.fsKpi; font.weight: Font.DemiBold; color: Theme.textPrimary }
                        }
                        Skeleton { width: parent.width * 0.8; height: 12; loaded: section.skelLoaded
                            Text { text: qsTr("mapped frames"); font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; color: Theme.textMuted }
                        }
                    }
                }
                Column {
                    spacing: Theme.sp2
                    anchors.verticalCenter: parent.verticalCenter
                    Button {
                        text: section.skelLoaded ? qsTr("Show loading") : qsTr("Load data")
                        variant: "secondary"
                        size: "sm"
                        onClicked: section.skelLoaded = !section.skelLoaded
                    }
                    Cap { text: section.skelLoaded ? qsTr("loaded: content crossfades in") : qsTr("loading: grey blocks with shimmer") }
                }
            }

            SubHead { text: "Empty state" }
            Rectangle {
                width: Math.min(parent.width, 520)
                height: emptyBox.height + 56
                radius: Theme.rLg
                color: Theme.bgCanvas
                border.width: 1
                border.color: Theme.borderStrong
                EmptyState {
                    id: emptyBox
                    x: 28
                    y: 28
                    width: parent.width - 56
                    icon: "film"
                    title: qsTr("No recordings yet")
                    text: qsTr("Import a gaze recording to start an analysis.")
                    actionText: qsTr("Import recording")
                    onActionTriggered: toastsMain.show("info", qsTr("Import"), qsTr("Choose a recording to import"))
                }
            }
        }
    }

    // ---- page host (A4) ----------------------------------------------------------------------
    Card {
        width: parent.width
        title: qsTr("PageHost (A4 page enter)")
        actions: [
            Button {
                text: section.pageB ? qsTr("Show page A") : qsTr("Show page B")
                variant: "secondary"
                size: "sm"
                onClicked: section.pageB = !section.pageB
            }
        ]
        Rectangle {
            width: parent.width
            height: 120
            radius: Theme.rMd
            color: Theme.bgCanvas
            border.width: 1
            border.color: Theme.borderDefault
            clip: true
            PageHost {
                anchors.fill: parent
                anchors.margins: 1
                page: section.pageB ? pageBComp : pageAComp
            }
        }
    }

    Component {
        id: pageAComp
        Rectangle {
            anchors.fill: parent
            color: Theme.bgSurface
            Text {
                anchors.centerIn: parent
                text: qsTr("Page A · fades out (80 ms), then this page fades in and rises 8 px")
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsBody
                font.weight: Font.DemiBold
                color: Theme.textPrimary
            }
        }
    }
    Component {
        id: pageBComp
        Rectangle {
            anchors.fill: parent
            color: Theme.primarySubtle
            Text {
                anchors.centerIn: parent
                text: qsTr("Page B · no slide, no overlap")
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsBody
                font.weight: Font.DemiBold
                color: Theme.primary
            }
        }
    }
}
