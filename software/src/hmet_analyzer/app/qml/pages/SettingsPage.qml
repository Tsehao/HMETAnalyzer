import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme
import components
import "templates"
import "settings"

// Settings page (Q5.15, T3 FormPage with left category nav + linked section cards + About).
Item {
    id: root

    required property var vm

    GuideTarget { key: "settings.downloadFolder"; target: downloadFolderRow }
    GuideTarget { key: "settings.batchDownload"; target: batchDownloadButton }

    readonly property var syncModes: [
        { "text": qsTr("Full-sample mapping (recommended)"), "value": "cross_fixation_keyframe_mast3r" },
        { "text": qsTr("Full-sample, per-fixation keyframes"), "value": "keyframe_mast3r" },
        { "text": qsTr("Samplewise MASt3R"), "value": "samplewise_mast3r" },
        { "text": qsTr("Visual Control CoTracker"), "value": "visual_control_cotracker" },
        { "text": qsTr("Legacy Anchor Tracking"), "value": "legacy_anchor_tracking" }
    ]

    function indexOfOption(opts, val) {
        if (!opts) return 0
        for (let i = 0; i < opts.length; i++) {
            if (String(opts[i].value) === String(val)) return i
        }
        return 0
    }

    function navSections(bottomOnly) {
        const list = root.vm ? (root.vm.sections || []) : []
        const out = []
        for (let i = 0; i < list.length; ++i) {
            const key = String(list[i].key || "")
            const isBottom = key === "feedback" || key === "about"
            if (bottomOnly ? isBottom : !isBottom)
                out.push(list[i])
        }
        return out
    }

    Component {
        id: navItemDelegate
        Item {
            id: rowItem
            required property var modelData
            readonly property bool active: root.vm.activeSection === modelData.key
            // The first tab starts at the workspace's top edge and About ends at its bottom
            // edge, where the workspace has rounded corners: there the tab joins the edge
            // flat and squares that corner instead of curving into the side border.
            readonly property bool atTop: root.navSections(false).length > 0
                && root.navSections(false)[0].key === modelData.key
            readonly property bool atBottom: modelData.key === "about"
            readonly property int panelRadius: Theme.rLg
            width: parent ? parent.width : 248
            height: 44
            z: active ? 20 : 1

            // Active seamless rounded tab + top/bottom concave fillets into rightPanel
            Item {
                visible: rowItem.active
                anchors.fill: parent

                // Left rounded pill body extending slightly into left gutter so icons align flush under CATEGORIES
                Rectangle {
                    x: -12
                    width: parent.width + 4
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    radius: Theme.rLg
                    color: Theme.bgSurface
                    border.width: 1
                    border.color: Theme.borderDefault
                }

                // Seamless white bridge erasing rightPanel's 1 px vertical border across the active tab
                Rectangle {
                    x: parent.width - 16
                    width: 17
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    anchors.topMargin: 1
                    anchors.bottomMargin: 1
                    color: Theme.bgSurface
                }

                // Horizontal border connectors between rounded pill and concave fillets
                Rectangle {
                    visible: !rowItem.atTop
                    x: parent.width - 16
                    width: 6
                    y: 0
                    height: 1
                    color: Theme.borderDefault
                }
                Rectangle {
                    visible: !rowItem.atBottom
                    x: parent.width - 16
                    width: 6
                    y: parent.height - 1
                    height: 1
                    color: Theme.borderDefault
                }

                // At the workspace's top or bottom edge: cover its rounded corner and run
                // the tab's border straight into the workspace's edge.
                Rectangle {
                    visible: rowItem.atTop
                    x: parent.width - 20
                    y: 1
                    width: 20 + rowItem.panelRadius
                    height: rowItem.panelRadius
                    color: Theme.bgSurface
                }
                Rectangle {
                    visible: rowItem.atTop
                    x: parent.width - 20
                    y: 0
                    width: 20 + rowItem.panelRadius
                    height: 1
                    color: Theme.borderDefault
                }
                Rectangle {
                    visible: rowItem.atBottom
                    x: parent.width - 20
                    y: parent.height - 1 - rowItem.panelRadius
                    width: 20 + rowItem.panelRadius
                    height: rowItem.panelRadius
                    color: Theme.bgSurface
                }
                Rectangle {
                    visible: rowItem.atBottom
                    x: parent.width - 20
                    y: parent.height - 1
                    width: 20 + rowItem.panelRadius
                    height: 1
                    color: Theme.borderDefault
                }

                // Top concave fillet curving tab top border upward into rightPanel left border
                Canvas {
                    id: topFillet
                    visible: !rowItem.atTop
                    x: parent.width - 10
                    y: -10
                    width: 11
                    height: 11
                    antialiasing: true
                    onVisibleChanged: if (visible) requestPaint()
                    Component.onCompleted: requestPaint()
                    onPaint: {
                        const ctx = getContext("2d")
                        ctx.reset()
                        ctx.fillStyle = Theme.bgSurface
                        ctx.beginPath()
                        ctx.moveTo(11, 0)
                        ctx.lineTo(11, 11)
                        ctx.lineTo(0, 11)
                        ctx.arc(0.5, 0.5, 10, Math.PI / 2, 0, true)
                        ctx.closePath()
                        ctx.fill()

                        ctx.strokeStyle = Theme.borderDefault
                        ctx.lineWidth = 1
                        ctx.beginPath()
                        ctx.arc(0.5, 0.5, 10, Math.PI / 2, 0, true)
                        ctx.stroke()
                    }
                }

                // Bottom concave fillet curving tab bottom border downward into rightPanel left border
                Canvas {
                    id: bottomFillet
                    visible: !rowItem.atBottom
                    x: parent.width - 10
                    y: parent.height - 1
                    width: 11
                    height: 11
                    antialiasing: true
                    onVisibleChanged: if (visible) requestPaint()
                    Component.onCompleted: requestPaint()
                    onPaint: {
                        const ctx = getContext("2d")
                        ctx.reset()
                        ctx.fillStyle = Theme.bgSurface
                        ctx.beginPath()
                        ctx.moveTo(11, 0)
                        ctx.lineTo(0, 0)
                        ctx.arc(0.5, 10.5, 10, -Math.PI / 2, 0, false)
                        ctx.lineTo(11, 11)
                        ctx.closePath()
                        ctx.fill()

                        ctx.strokeStyle = Theme.borderDefault
                        ctx.lineWidth = 1
                        ctx.beginPath()
                        ctx.arc(0.5, 10.5, 10, -Math.PI / 2, 0, false)
                        ctx.stroke()
                    }
                }

                // Left primary accent bar
                Rectangle {
                    x: -9
                    anchors.verticalCenter: parent.verticalCenter
                    width: 3
                    height: 24
                    radius: 1.5
                    color: Theme.primary
                }
            }

            // Inactive / hover pill
            Rectangle {
                visible: !rowItem.active
                x: -12
                width: parent.width + 2
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                radius: Theme.rMd
                color: navMouse.containsMouse ? Theme.bgHover : "transparent"
            }

            // Icons align pixel-flush under "C" of CATEGORIES and "S" of Settings
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: -1
                anchors.rightMargin: 16
                spacing: 11
                Icon {
                    name: rowItem.modelData.icon
                    size: 18
                    color: rowItem.active ? Theme.primary : (navMouse.containsMouse ? Theme.textPrimary : Theme.textSecondary)
                }
                Text {
                    Layout.fillWidth: true
                    text: rowItem.modelData.label
                    elide: Text.ElideRight
                    color: rowItem.active ? Theme.primary : Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: 16
                    font.weight: rowItem.active ? Theme.weightSemibold : Theme.weightMedium
                }
            }

            MouseArea {
                id: navMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.vm.selectSection(rowItem.modelData.key)
            }
        }
    }

    FormPage {
        id: formPage
        anchors.fill: parent
        title: qsTr("Settings")
        subtitle: root.vm.activeSection === "about"
            ? qsTr("Software version, core engine, algorithms, AI models, and citation details")
            : root.vm.activeSection === "feedback"
                ? qsTr("Report bugs, share suggestions, and locate application log files")
                : qsTr("Software environment and default preferences — per-run parameters live with each project")
        maxContentWidth: 0
        alignLeft: true
        fitViewport: true

        headerActions: [
            Button {
                text: qsTr("Back")
                variant: "ghost"
                size: "sm"
                onClicked: root.vm.goBack()
            },
            Button {
                visible: root.vm.activeSection !== "about" && root.vm.activeSection !== "feedback" && root.vm.activeSection !== "hardware" && root.vm.activeSection !== "assistant"
                text: qsTr("Discard")
                variant: "secondary"
                size: "sm"
                enabled: root.vm.dirty
                onClicked: root.vm.discardSettings()
            },
            Button {
                visible: root.vm.activeSection !== "about" && root.vm.activeSection !== "feedback" && root.vm.activeSection !== "hardware" && root.vm.activeSection !== "assistant"
                text: qsTr("Save changes")
                variant: "primary"
                size: "sm"
                enabled: root.vm.dirty && root.vm.valid
                onClicked: root.vm.applySettings()
            }
        ]

        // The rail and the workspace fill the window. The rail never scrolls; About sits at its
        // bottom, on the same line as the sidebar's Collapse button. Only the workspace scrolls.
        RowLayout {
            width: parent.width
            height: formPage.fitHeight
            spacing: 0

            Item {
                id: leftRail
                z: 10
                Layout.preferredWidth: 248
                Layout.minimumWidth: 236
                Layout.fillHeight: true

                ColumnLayout {
                    anchors.fill: parent
                    spacing: 0

                    Column {
                        Layout.fillWidth: true
                        spacing: 4

                        Repeater {
                            model: root.navSections(false)
                            delegate: navItemDelegate
                        }
                    }

                    Item {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.minimumHeight: 28
                    }

                    Column {
                        Layout.fillWidth: true
                        spacing: 10

                        Rectangle {
                            width: parent.width - 14
                            height: 1
                            color: Theme.borderDefault
                        }

                        Column {
                            width: parent.width
                            spacing: 4

                            Repeater {
                                model: root.navSections(true)
                                delegate: navItemDelegate
                            }
                        }
                    }
                }
            }

            // Right rounded workspace card: fills the height and scrolls its own content.
            Rectangle {
                id: rightPanel
                z: 2
                Layout.fillWidth: true
                Layout.fillHeight: true
                color: Theme.bgSurface
                radius: Theme.rLg
                border.width: 1
                border.color: Theme.borderDefault

                Flickable {
                    id: rightScroll
                    readonly property int pad: (root.vm.activeSection === "about" || root.vm.activeSection === "feedback") ? 16 : 8
                    anchors.fill: parent
                    anchors.margins: 1
                    clip: true
                    contentWidth: width
                    contentHeight: rightCol.implicitHeight + 2 * pad
                    boundsBehavior: Flickable.StopAtBounds
                    interactive: contentHeight > height

                    // Each category opens at its top.
                    Connections {
                        target: root.vm
                        function onSectionChanged() { rightScroll.contentY = 0 }
                    }

                Column {
                    id: rightCol
                    x: rightScroll.pad - 1
                    y: rightScroll.pad - 1
                    width: rightScroll.width - 2 * (rightScroll.pad - 1)
                    spacing: Theme.sp4

                // ----------------------------------------------------------
                // 1. Storage
                // ----------------------------------------------------------
                Card {
                    visible: root.vm.activeSection === "storage"
                    width: parent.width
                    color: "transparent"
                    border.width: 0
                    title: qsTr("Storage")
                    actions: [
                        Button {
                            text: qsTr("Reset defaults")
                            variant: "ghost"
                            size: "sm"
                            onClicked: root.vm.resetSectionDefaults("general")
                        }
                    ]

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("New-project default location"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Where new projects are created"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Input { Layout.preferredWidth: 280; text: root.vm.defaultWorkspaceRoot; onTextChanged: root.vm.defaultWorkspaceRoot = text }
                        Button { text: qsTr("Browse…"); variant: "secondary"; size: "sm"; onClicked: root.vm.browseWorkspaceRoot() }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Default export location"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Statistics exports start here"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Input { Layout.preferredWidth: 280; placeholderText: qsTr("Default project exports folder"); text: root.vm.defaultExportRoot; onTextChanged: root.vm.defaultExportRoot = text }
                        Button { text: qsTr("Browse…"); variant: "secondary"; size: "sm"; onClicked: root.vm.browseExportRoot() }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Log location"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Application and run logs (applies on restart)"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Input { Layout.preferredWidth: 280; placeholderText: "%LOCALAPPDATA%\\HMET\\logs"; text: root.vm.logLocation; onTextChanged: root.vm.logLocation = text }
                        Button { text: qsTr("Browse…"); variant: "secondary"; size: "sm"; onClicked: root.vm.browseLogLocation() }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("GPS basemap library"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Offline tiles used by GPS Epoch"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Input { Layout.preferredWidth: 280; placeholderText: qsTr("Optional offline tiles folder"); text: root.vm.basemapLibrary; onTextChanged: root.vm.basemapLibrary = text }
                        Button { text: qsTr("Browse…"); variant: "secondary"; size: "sm"; onClicked: root.vm.browseBasemapLibrary() }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    // Imported basemap files (copied into the app's own basemap folder).
                    Column {
                        objectName: "settingsBasemapImport"
                        width: parent.width
                        spacing: Theme.sp2

                        RowLayout {
                            width: parent.width
                            spacing: Theme.sp2
                            Column {
                                Layout.fillWidth: true
                                spacing: 2
                                Text { text: qsTr("Imported basemaps"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                                Text {
                                    width: parent.width
                                    wrapMode: Text.WordWrap
                                    text: qsTr("Import basemap files you already have, for example when there is no network. They are copied into the app and used by GPS Epoch and Epoch Review automatically.")
                                    color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13
                                }
                            }
                            Button { text: qsTr("Open folder"); variant: "ghost"; size: "sm"; onClicked: root.vm.openBasemapFolder() }
                            Button {
                                objectName: "settingsBasemapImportButton"
                                text: qsTr("Import basemap files…")
                                variant: "secondary"
                                size: "sm"
                                enabled: !root.vm.basemapBusy
                                onClicked: root.vm.importBasemaps()
                            }
                        }

                        Repeater {
                            model: root.vm.basemapItems
                            delegate: Rectangle {
                                required property var modelData
                                width: parent ? parent.width : 0
                                height: 48
                                radius: Theme.rMd
                                color: Theme.bgSubtle
                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: Theme.sp3
                                    anchors.rightMargin: Theme.sp1
                                    spacing: Theme.sp3
                                    Column {
                                        Layout.fillWidth: true
                                        spacing: 1
                                        Text {
                                            width: parent.width
                                            elide: Text.ElideMiddle
                                            text: modelData.name + "  ·  " + modelData.fileName
                                            color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel
                                        }
                                        Text {
                                            width: parent.width
                                            elide: Text.ElideRight
                                            text: modelData.zoom + "  ·  " + modelData.size
                                                  + (modelData.area ? "  ·  " + modelData.area : "")
                                            color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                                        }
                                    }
                                    // The GPS map's satellite view uses satellite files; its street view prefers street maps.
                                    Select {
                                        Layout.preferredWidth: 128
                                        size: "sm"
                                        model: [qsTr("Satellite"), qsTr("Street map")]
                                        currentIndex: modelData.mapType === "road" ? 1 : 0
                                        enabled: !root.vm.basemapBusy
                                        onActivated: (idx) => root.vm.setBasemapType(modelData.fileName, idx === 1 ? "road" : "satellite")
                                    }
                                    IconButton {
                                        icon: "trash"
                                        tooltip: qsTr("Remove this basemap")
                                        enabled: !root.vm.basemapBusy
                                        onClicked: root.vm.removeBasemap(modelData.fileName)
                                    }
                                }
                            }
                        }

                        Text {
                            visible: root.vm.basemapItems.length === 0 && !root.vm.basemapBusy
                            width: parent.width
                            text: qsTr("No basemap imported yet.")
                            color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                        }

                        ProgressBar {
                            visible: root.vm.basemapBusy
                            width: parent.width
                            value: root.vm.basemapProgress
                        }

                        RowLayout {
                            visible: root.vm.basemapStatus !== ""
                            width: parent.width
                            spacing: 6
                            Icon {
                                visible: root.vm.basemapStatusError
                                Layout.alignment: Qt.AlignTop
                                Layout.topMargin: 2
                                name: "alert"
                                size: 13
                                color: Theme.danger
                            }
                            Text {
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                                text: root.vm.basemapStatus
                                color: root.vm.basemapStatusError ? Theme.textPrimary : Theme.textSecondary
                                font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                            }
                        }

                        // Guidance: the app does not download maps; it explains where to get
                        // map data that may be saved offline and how to turn it into MBTiles.
                        Rectangle {
                            id: basemapGuide
                            width: parent.width
                            height: guideCol.implicitHeight + 2 * Theme.sp3
                            radius: Theme.rMd
                            color: Theme.bgSurface
                            border.width: 1
                            border.color: Theme.borderDefault

                            function link(url, label) {
                                return "<a href=\"" + url + "\" style=\"color:" + Theme.textPrimary + "\">" + label + "</a>"
                            }

                            Column {
                                id: guideCol
                                x: Theme.sp3
                                y: Theme.sp3
                                width: parent.width - 2 * Theme.sp3
                                spacing: Theme.sp2

                                Text {
                                    text: qsTr("How to get a basemap file")
                                    color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.DemiBold
                                }
                                Repeater {
                                    model: [
                                        qsTr("1. Download map data that may be saved offline. Street maps for China, Japan and every other country: OpenStreetMap extracts from Geofabrik, %1 (free, commercial use allowed; credit \"© OpenStreetMap contributors\"). Satellite images: Sentinel-2 from the Copernicus Browser, %2 (10 m, free, commercial use allowed), or Landsat from USGS EarthExplorer, %3 (30 m, public domain). Japan: map data from the Geospatial Information Authority of Japan (GSI), %4; credit the source and read the GSI terms before use.")
                                            .arg(basemapGuide.link("https://download.geofabrik.de/", "download.geofabrik.de"))
                                            .arg(basemapGuide.link("https://browser.dataspace.copernicus.eu/", "browser.dataspace.copernicus.eu"))
                                            .arg(basemapGuide.link("https://earthexplorer.usgs.gov/", "earthexplorer.usgs.gov"))
                                            .arg(basemapGuide.link("https://fgd.gsi.go.jp/download/", "fgd.gsi.go.jp")),
                                        qsTr("2. Make an MBTiles file in %1 (free): open the downloaded data, then run Processing > Raster tools > Generate XYZ tiles (MBTiles). Cover only the area of your drives; zoom 10 to 17 suits driving, and each extra zoom level makes the file about four times larger.")
                                            .arg(basemapGuide.link("https://qgis.org/", "QGIS")),
                                        qsTr("3. Click Import basemap files above, then choose Satellite or Street map for each file. A recording uses the file that covers its GPS track.")
                                    ]
                                    delegate: Text {
                                        required property string modelData
                                        width: guideCol.width
                                        wrapMode: Text.WordWrap
                                        textFormat: Text.StyledText
                                        text: modelData
                                        onLinkActivated: (url) => Qt.openUrlExternally(url)
                                        color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                                        lineHeight: 1.25
                                        HoverHandler { cursorShape: parent.hoveredLink !== "" ? Qt.PointingHandCursor : Qt.ArrowCursor }
                                    }
                                }

                                Text {
                                    text: qsTr("Good to know")
                                    color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsLabel; font.weight: Font.DemiBold
                                }
                                Repeater {
                                    model: [
                                        qsTr("Files that work: raster MBTiles (.mbtiles) with PNG, JPEG or WebP tiles in the Web Mercator grid (EPSG:3857), which QGIS and most tile tools write."),
                                        qsTr("Do not save tiles in bulk from online map services such as the OpenStreetMap tile server, Google Maps, AMap or Baidu: their terms forbid it."),
                                        qsTr("Not supported: vector tiles (.pbf, vector MBTiles, PMTiles) and Chinese web maps in GCJ-02 or BD-09 coordinates (AMap, Baidu, Tencent), whose roads are shifted by up to several hundred metres from the GPS track.")
                                    ]
                                    delegate: Text {
                                        required property string modelData
                                        width: guideCol.width
                                        wrapMode: Text.WordWrap
                                        text: "•  " + modelData
                                        color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption
                                        lineHeight: 1.25
                                    }
                                }
                            }
                        }
                    }
                }

                // ----------------------------------------------------------
                // 2. Interface
                // ----------------------------------------------------------
                Card {
                    visible: root.vm.activeSection === "interface"
                    width: parent.width
                    color: "transparent"
                    border.width: 0
                    title: qsTr("Interface")

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Interface language"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Switches UI labels between Chinese and English"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Segmented {
                            model: ["中文", "English"]
                            currentIndex: root.vm.language === "zh_CN" ? 0 : 1
                            onActivated: (idx) => {
                                root.vm.language = idx === 0 ? "zh_CN" : "en"
                            }
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Animations"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text {
                                text: root.vm.motionMode === "system"
                                      ? (root.vm.systemReducesMotion
                                         ? qsTr("Following Windows: animations are off, so only short fades are kept")
                                         : qsTr("Following Windows: animations are on"))
                                      : (root.vm.motionMode === "reduce"
                                         ? qsTr("No movement or zoom; only short fades are kept")
                                         : qsTr("All page and panel animations are on"))
                                color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13
                            }
                        }
                        Segmented {
                            model: [qsTr("Follow system"), qsTr("Reduced"), qsTr("Full")]
                            currentIndex: root.vm.motionMode === "reduce" ? 1 : (root.vm.motionMode === "full" ? 2 : 0)
                            onActivated: (idx) => {
                                root.vm.motionMode = idx === 1 ? "reduce" : (idx === 2 ? "full" : "system")
                            }
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        id: onboardingRow
                        width: parent.width
                        spacing: Theme.sp3
                        // Set when the switch is turned on here: the tours start on the next
                        // page the user opens, so say so instead of showing nothing.
                        property bool justEnabled: false
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Onboarding tour"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text {
                                width: parent.width
                                wrapMode: Text.WordWrap
                                text: qsTr("Show a step-by-step tour the first time you open each page. Turning it back on shows every page's tour again.")
                                color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13
                            }
                            RowLayout {
                                width: parent.width
                                visible: onboardingRow.justEnabled && root.vm.onboardingEnabled
                                spacing: 6
                                Icon {
                                    Layout.alignment: Qt.AlignTop
                                    Layout.topMargin: 2
                                    name: "check"
                                    size: 13
                                    color: Theme.success
                                }
                                Text {
                                    Layout.fillWidth: true
                                    wrapMode: Text.WordWrap
                                    text: qsTr("Tours are on again. Each page shows its tour the next time you open it, for example Welcome or Overview.")
                                    color: Theme.textSecondary; font.family: Theme.fontFamily; font.pixelSize: 13
                                }
                            }
                        }
                        Switch {
                            checked: root.vm.onboardingEnabled
                            onToggled: (v) => {
                                onboardingRow.justEnabled = v
                                root.vm.onboardingEnabled = v
                            }
                        }
                    }
                }

                // ----------------------------------------------------------
                // 3. Video decoding & external camera
                // ----------------------------------------------------------
                Card {
                    visible: root.vm.activeSection === "video"
                    width: parent.width
                    color: "transparent"
                    border.width: 0
                    title: qsTr("Video decoding & External camera")
                    actions: [
                        Button {
                            text: qsTr("Reset defaults")
                            variant: "ghost"
                            size: "sm"
                            onClicked: root.vm.resetSectionDefaults("video")
                        }
                    ]

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Video decoding preference"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Hardware decode when available, or strict software decoding"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Select {
                            Layout.preferredWidth: 230
                            model: [
                                { "text": qsTr("Auto (hardware first)"), "value": "auto" },
                                { "text": qsTr("Software fallback"), "value": "software_only" }
                            ]
                            currentIndex: root.vm.decodeMode === "software_only" ? 1 : 0
                            onActivated: (idx) => {
                                root.vm.decodeMode = idx === 1 ? "software_only" : "auto"
                            }
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Auto-discover external camera video"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Search recording folders for action / external camera files"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Switch {
                            checked: root.vm.autoDiscoverExternalVideo
                            onToggled: (v) => { root.vm.autoDiscoverExternalVideo = v }
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("External camera display label"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Label shown in Sync and analysis source selectors"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Input {
                            Layout.preferredWidth: 260
                            text: root.vm.externalVideoLabel
                            onTextChanged: root.vm.externalVideoLabel = text
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("External video search basenames"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Comma-separated extensionless stems (highest priority first)"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Input {
                            Layout.preferredWidth: 340
                            text: root.vm.externalVideoNames
                            onTextChanged: root.vm.externalVideoNames = text
                        }
                    }
                }

                // ----------------------------------------------------------
                // 4. Sync defaults
                // ----------------------------------------------------------
                Card {
                    visible: root.vm.activeSection === "sync"
                    width: parent.width
                    color: "transparent"
                    border.width: 0
                    title: qsTr("Sync defaults")
                    actions: [
                        Button {
                            text: qsTr("Reset defaults")
                            variant: "ghost"
                            size: "sm"
                            onClicked: root.vm.resetSectionDefaults("sync")
                        }
                    ]

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Spatial mapping mode"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Default method for mapping samples to the external video"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Select {
                            Layout.preferredWidth: 280
                            model: root.syncModes
                            currentIndex: root.indexOfOption(root.syncModes, root.vm.syncMappingMode)
                            onActivated: (idx) => {
                                if (idx >= 0 && idx < root.syncModes.length)
                                    root.vm.syncMappingMode = root.syncModes[idx].value
                            }
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Default output profile"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Files written by each mapping run"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Segmented {
                            readonly property var profiles: ["preview", "results_only", "standard"]
                            model: [qsTr("Result table"), qsTr("+ Debug frames"), qsTr("Full QA")]
                            currentIndex: root.vm.syncOutputProfile === "full"
                                          ? 2 : Math.max(0, profiles.indexOf(root.vm.syncOutputProfile))
                            onActivated: (idx) => {
                                root.vm.syncOutputProfile = profiles[idx]
                            }
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("P2 local homography RANSAC threshold"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Normalized image-plane tolerance (0.010 – 0.050)"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Input {
                            Layout.preferredWidth: 140
                            text: root.vm.syncRansacThreshold
                            onTextChanged: root.vm.syncRansacThreshold = text
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("MASt3R input size"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text {
                                width: parent.width
                                wrapMode: Text.WordWrap
                                text: qsTr("Smaller images make each match faster, so more video frames are matched in the same time. 256 px loses accuracy.")
                                color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13
                            }
                        }
                        Segmented {
                            readonly property var sizes: [256, 384, 512]
                            model: [qsTr("256 px"), qsTr("384 px (recommended)"), qsTr("512 px")]
                            currentIndex: Math.max(0, sizes.indexOf(root.vm.syncMast3rInputSize))
                            onActivated: (idx) => { root.vm.syncMast3rInputSize = sizes[idx] }
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("MASt3R precision"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text {
                                width: parent.width
                                wrapMode: Text.WordWrap
                                text: qsTr("FP16 needs an NVIDIA GPU; without one, FP32 is used.")
                                color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13
                            }
                        }
                        Segmented {
                            readonly property var precisions: ["fp16", "fp32"]
                            model: [qsTr("FP16 (recommended)"), qsTr("FP32")]
                            currentIndex: Math.max(0, precisions.indexOf(root.vm.syncMast3rPrecision))
                            onActivated: (idx) => { root.vm.syncMast3rPrecision = precisions[idx] }
                        }
                    }
                }

                // ----------------------------------------------------------
                // 5. AOI mapping defaults
                // ----------------------------------------------------------
                Card {
                    visible: root.vm.activeSection === "aoi"
                    width: parent.width
                    color: "transparent"
                    border.width: 0
                    title: qsTr("AOI mapping defaults")
                    actions: [
                        Button {
                            text: qsTr("Reset defaults")
                            variant: "ghost"
                            size: "sm"
                            onClicked: root.vm.resetSectionDefaults("aoi")
                        }
                    ]

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Frame sampling coverage"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Default V3 fixation-frame sampling density (slow = 25%, medium = 50%, fast = 100%)"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Segmented {
                            model: [qsTr("Slow (25%)"), qsTr("Medium (50%)"), qsTr("Fast (100%)")]
                            currentIndex: root.vm.aoiCoverageMode === "medium" ? 1 : (root.vm.aoiCoverageMode === "fast" ? 2 : 0)
                            onActivated: (idx) => {
                                root.vm.aoiCoverageMode = idx === 1 ? "medium" : (idx === 2 ? "fast" : "slow")
                            }
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Spatial shortlist candidates per frame"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Maximum DINOv2 / mask proposals evaluated per fixation frame (≥ 1)"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Stepper {
                            from: 1
                            to: 20
                            value: root.vm.aoiShortlistMax
                            onValueModified: (v) => { root.vm.aoiShortlistMax = v }
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Minimum matched score (0.00 – 1.00)"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Fixations below this confidence are flagged for manual AOI review"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Input {
                            Layout.preferredWidth: 140
                            text: root.vm.aoiScoreMin
                            onTextChanged: root.vm.aoiScoreMin = text
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: qsTr("Minimum matched margin (0.00 – 1.00)"); color: Theme.textPrimary; font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.Medium }
                            Text { text: qsTr("Required gap between top-1 and top-2 AOI scores to avoid ambiguity"); color: Theme.textMuted; font.family: Theme.fontFamily; font.pixelSize: 13 }
                        }
                        Input {
                            Layout.preferredWidth: 140
                            text: root.vm.aoiMarginMin
                            onTextChanged: root.vm.aoiMarginMin = text
                        }
                    }
                }

                // ----------------------------------------------------------
                // 6. GPU & hardware
                // ----------------------------------------------------------
                Card {
                    visible: root.vm.activeSection === "hardware"
                    width: parent.width
                    color: "transparent"
                    border.width: 0
                    title: qsTr("GPU & hardware")
                    actions: [
                        Badge {
                            text: root.vm.cudaAvailable ? qsTr("CUDA available") : qsTr("CPU mode")
                            tone: root.vm.cudaAvailable ? "success" : "neutral"
                        },
                        Badge {
                            text: root.vm.gpuTier
                            tone: "info"
                        },
                        Button {
                            text: root.vm.hardwareRefreshing ? qsTr("Checking…") : qsTr("Refresh probe")
                            icon: "refresh"
                            variant: "secondary"
                            size: "sm"
                            enabled: !root.vm.hardwareRefreshing
                            onClicked: root.vm.refreshHardware()
                        }
                    ]

                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp3
                        Text {
                            Layout.fillWidth: true
                            text: root.vm.hardwareSummary
                            elide: Text.ElideRight
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Font.Medium
                        }
                        Text {
                            visible: root.vm.hardwareProbedAt !== ""
                            text: root.vm.hardwareProbedAt
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: Theme.borderDefault }

                    Column {
                        width: parent.width
                        spacing: Theme.sp2

                        Repeater {
                            model: root.vm.hardwareItems
                            delegate: RowLayout {
                                required property var modelData
                                width: parent.width
                                spacing: Theme.sp3

                                Column {
                                    Layout.preferredWidth: 200
                                    spacing: 1
                                    Text {
                                        text: modelData.label || ""
                                        color: Theme.textSecondary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsCaption
                                        font.weight: Font.Medium
                                    }
                                    Text {
                                        visible: (modelData.detail || "") !== ""
                                        text: modelData.detail || ""
                                        elide: Text.ElideRight
                                        color: Theme.textMuted
                                        font.family: Theme.fontFamily
                                        font.pixelSize: 11
                                    }
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: modelData.value || ""
                                    elide: Text.ElideMiddle
                                    color: Theme.textPrimary
                                    font.family: Theme.fontMono
                                    font.pixelSize: Theme.fsCaption
                                }
                                Badge {
                                    text: modelData.status === "ok" ? qsTr("Ready") : (modelData.status === "error" ? qsTr("Error") : qsTr("Unavailable"))
                                    tone: modelData.status === "ok" ? "success" : (modelData.status === "error" ? "danger" : "neutral")
                                }
                            }
                        }
                    }
                }

                // ----------------------------------------------------------
                // 7. Model checkpoints
                // ----------------------------------------------------------
                Card {
                    visible: root.vm.activeSection === "models"
                    width: parent.width
                    color: "transparent"
                    border.width: 0
                    title: qsTr("Model checkpoints")
                    count: String(root.vm.modelCheckpoints.length)
                    actions: [
                        Button {
                            text: qsTr("Scan folder…")
                            icon: "search"
                            variant: "secondary"
                            size: "sm"
                            loading: root.vm.modelScanBusy
                            onClicked: root.vm.browseAndScanModelFolder()
                        },
                        Button {
                            text: qsTr("Clear links")
                            variant: "ghost"
                            size: "sm"
                            onClicked: root.vm.resetSectionDefaults("model_import")
                        },
                        Button {
                            objectName: "settingsNetworkCheckButton"
                            text: qsTr("Check network")
                            icon: "globe"
                            variant: "secondary"
                            size: "sm"
                            loading: root.vm.networkCheckBusy
                            enabled: !root.vm.networkCheckBusy
                            onClicked: root.vm.runNetworkCheck()
                        },
                        Button {
                            id: batchDownloadButton
                            objectName: "settingsBatchDownloadButton"
                            text: qsTr("Batch download")
                            icon: "download"
                            variant: "primary"
                            size: "sm"
                            enabled: root.vm.missingDownloadCount > 0 && !root.vm.downloadBusy && !root.vm.modelScanBusy
                            onClicked: {
                                dialog.returnItem = batchDownloadButton
                                root.vm.openBatchDownload()
                            }
                        }
                    ]

                    InlineAlert {
                        width: parent.width
                        tone: "info"
                        text: root.vm.modelScanStatus
                    }

                    InlineAlert {
                        objectName: "settingsNetworkCheckResult"
                        visible: !!root.vm.networkCheckResult.title
                        width: parent.width
                        tone: root.vm.networkCheckResult.tone || "info"
                        title: root.vm.networkCheckResult.title || ""
                        text: root.vm.networkCheckResult.advice || ""
                    }

                    Text {
                        objectName: "settingsNetworkMirrorHint"
                        visible: !!root.vm.networkCheckResult.mirrorHint
                        width: parent.width
                        text: root.vm.networkCheckResult.mirrorHint || ""
                        wrapMode: Text.WordWrap
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }

                    Column {
                        objectName: "settingsNetworkCheckRows"
                        visible: !!root.vm.networkCheckResult.title
                        width: parent.width
                        spacing: Theme.sp1

                        Repeater {
                            model: root.vm.networkCheckResult.rows || []
                            delegate: Row {
                                required property var modelData
                                width: parent.width
                                spacing: Theme.sp2

                                Text {
                                    width: Math.round(parent.width * 0.5)
                                    elide: Text.ElideRight
                                    text: modelData.host
                                    color: Theme.textSecondary
                                    font.family: Theme.fontMono
                                    font.pixelSize: Theme.fsMicro
                                }
                                Row {
                                    width: parent.width - Math.round(parent.width * 0.5) - Theme.sp2
                                    spacing: 6
                                    Rectangle {
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: 6
                                        height: 6
                                        radius: 3
                                        color: modelData.ok ? Theme.success : Theme.danger
                                    }
                                    Text {
                                        width: parent.width - 12
                                        anchors.verticalCenter: parent.verticalCenter
                                        elide: Text.ElideRight
                                        text: modelData.text
                                        color: Theme.textPrimary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fsMicro
                                    }
                                }
                            }
                        }
                    }

                    RowLayout {
                        id: downloadFolderRow
                        width: parent.width
                        spacing: Theme.sp3

                        Column {
                            Layout.fillWidth: true
                            spacing: 2
                            Text {
                                text: qsTr("Download folder")
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fsLabel
                                font.weight: Font.Medium
                            }
                            Text {
                                width: parent.width
                                elide: Text.ElideMiddle
                                text: root.vm.downloadRoot
                                color: Theme.textMuted
                                font.family: Theme.fontMono
                                font.pixelSize: Theme.fsMicro
                            }
                        }

                        Badge {
                            text: root.vm.downloadRootMode
                            tone: "neutral"
                        }

                        Button {
                            text: qsTr("Change…")
                            variant: "secondary"
                            size: "sm"
                            enabled: !root.vm.downloadBusy && !root.vm.modelScanBusy
                            onClicked: root.vm.browseModelDownloadRoot()
                        }
                    }


                    Column {
                        width: parent.width
                        spacing: Theme.sp2

                        Repeater {
                            model: root.vm.modelCheckpoints
                            delegate: Rectangle {
                                required property var modelData
                                readonly property bool isDownloading: root.vm.activeDownloadKey === modelData.asset_key
                                // Batch queue state of this row: queued, running, failed, done, skipped, stopped or "".
                                // Installed or linked by hand since: the old batch result no longer applies.
                                readonly property string queueState: modelData.missing === true
                                    ? (root.vm.downloadQueueStates[modelData.asset_key] || "") : ""
                                width: parent.width
                                height: rowLayout.implicitHeight + 2 * Theme.sp2
                                radius: Theme.rMd
                                color: Theme.bgCanvas
                                border.width: 1
                                border.color: Theme.borderDefault

                                RowLayout {
                                    id: rowLayout
                                    anchors.fill: parent
                                    anchors.margins: Theme.sp2
                                    spacing: Theme.sp3

                                    Column {
                                        Layout.fillWidth: true
                                        spacing: 2

                                        Row {
                                            spacing: Theme.sp2
                                            Text {
                                                text: modelData.component || ""
                                                color: Theme.textPrimary
                                                font.family: Theme.fontFamily
                                                font.pixelSize: Theme.fsLabel
                                                font.weight: Font.Medium
                                            }
                                            Badge {
                                                text: modelData.size_mb || ""
                                                tone: "neutral"
                                            }
                                            Badge {
                                                text: modelData.license || ""
                                                tone: (modelData.commercial_use_allowed === false || modelData.redistribution_allowed === false) ? "warning" : "neutral"
                                            }
                                        }

                                        Text {
                                            width: parent.width
                                            elide: Text.ElideMiddle
                                            text: isDownloading && root.vm.activeDownloadText !== ""
                                                  ? root.vm.activeDownloadText
                                                  : "%1 · SHA-256 %2".arg(modelData.location || "").arg(modelData.sha256_short || "")
                                            color: Theme.textMuted
                                            font.family: Theme.fontMono
                                            font.pixelSize: Theme.fsMicro
                                        }

                                        ProgressBar {
                                            visible: isDownloading
                                            width: parent.width
                                            indeterminate: root.vm.activeDownloadProgress < 0
                                            value: Math.max(0, root.vm.activeDownloadProgress)
                                        }
                                    }

                                    Badge {
                                        text: queueState === "queued" ? qsTr("Waiting")
                                              : queueState === "failed" ? qsTr("Failed")
                                              : (modelData.status || "")
                                        tone: queueState === "failed" ? "danger"
                                              : queueState === "queued" ? "neutral"
                                              : (modelData.tone || "neutral")
                                    }

                                    // A queued row has no button of its own: the batch owns it until it finishes.
                                    Button {
                                        id: modelDownloadButton
                                        visible: !isDownloading && queueState !== "queued" && modelData.missing === true && modelData.downloadable === true
                                        text: qsTr("Download")
                                        variant: "secondary"
                                        size: "sm"
                                        enabled: !root.vm.downloadBusy && !root.vm.modelScanBusy
                                        onClicked: {
                                            dialog.returnItem = modelDownloadButton
                                            root.vm.requestModelDownload(modelData.asset_key)
                                        }
                                    }

                                    Button {
                                        visible: isDownloading
                                        text: qsTr("Cancel")
                                        variant: "secondary"
                                        size: "sm"
                                        onClicked: root.vm.cancelActiveDownload()
                                    }

                                    Button {
                                        visible: !isDownloading
                                        text: qsTr("Link…")
                                        variant: "secondary"
                                        size: "sm"
                                        enabled: !root.vm.downloadBusy && !root.vm.modelScanBusy
                                        onClicked: root.vm.browseAndVerifyModelAsset(modelData.asset_key)
                                    }

                                    IconButton {
                                        visible: !isDownloading && modelData.linked === true
                                        enabled: !root.vm.downloadBusy && !root.vm.modelScanBusy
                                        icon: "x"
                                        size: 28
                                        tooltip: qsTr("Clear link")
                                        onClicked: root.vm.clearModelLink(modelData.asset_key)
                                    }
                                }
                            }
                        }
                    }


                    RowLayout {
                        width: parent.width
                        spacing: Theme.sp2
                        Text {
                            text: qsTr("Third-party open-source libraries")
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsLabel
                            font.weight: Theme.weightSemibold
                        }
                        Badge {
                            text: String(root.vm.thirdPartySources.length)
                            tone: "neutral"
                        }
                    }

                    Column {
                        width: parent.width
                        spacing: Theme.sp2

                        Repeater {
                            model: root.vm.thirdPartySources
                            delegate: Rectangle {
                                required property var modelData
                                readonly property bool isDownloading: root.vm.activeDownloadKey === modelData.item_key
                                // PyTorch only: the installed CPU build can be replaced by the GPU build.
                                readonly property bool canReplace: modelData.replace_with_cuda === true
                                readonly property bool needsDriver: modelData.needs_driver === true
                                readonly property string queueState: modelData.present !== true || canReplace
                                    ? (root.vm.downloadQueueStates[modelData.item_key] || "") : ""
                                width: parent.width
                                height: libRowLayout.implicitHeight + 2 * Theme.sp2
                                radius: Theme.rMd
                                color: Theme.bgCanvas
                                border.width: 1
                                border.color: Theme.borderDefault

                                RowLayout {
                                    id: libRowLayout
                                    anchors.fill: parent
                                    anchors.margins: Theme.sp2
                                    spacing: Theme.sp3

                                    Column {
                                        Layout.fillWidth: true
                                        spacing: 2

                                        Row {
                                            spacing: Theme.sp2
                                            Text {
                                                text: modelData.display_name || modelData.name || ""
                                                color: Theme.textPrimary
                                                font.family: Theme.fontFamily
                                                font.pixelSize: Theme.fsLabel
                                                font.weight: Font.Medium
                                            }
                                            Badge {
                                                visible: text !== ""
                                                text: modelData.revision_short || ""
                                                tone: "neutral"
                                            }
                                            Badge {
                                                text: modelData.license || ""
                                                tone: "warning"
                                            }
                                        }

                                        Text {
                                            width: parent.width
                                            elide: Text.ElideMiddle
                                            text: isDownloading && root.vm.activeDownloadText !== ""
                                                  ? root.vm.activeDownloadText
                                                  : (modelData.location || "")
                                            color: Theme.textMuted
                                            font.family: Theme.fontMono
                                            font.pixelSize: Theme.fsMicro
                                        }

                                        Text {
                                            visible: text !== "" && !isDownloading
                                            width: parent.width
                                            wrapMode: Text.WordWrap
                                            text: modelData.hint || ""
                                            color: Theme.textSecondary
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsCaption
                                        }

                                        ProgressBar {
                                            visible: isDownloading
                                            width: parent.width
                                            indeterminate: root.vm.activeDownloadProgress < 0
                                            value: Math.max(0, root.vm.activeDownloadProgress)
                                        }
                                    }

                                    Badge {
                                        text: queueState === "queued" ? qsTr("Waiting")
                                              : queueState === "failed" ? qsTr("Failed")
                                              : (modelData.status || "")
                                        tone: queueState === "failed" ? "danger"
                                              : queueState === "queued" ? "neutral"
                                              : (modelData.tone || "neutral")
                                    }

                                    Button {
                                        visible: needsDriver && !isDownloading && queueState !== "queued"
                                        text: qsTr("Get driver")
                                        variant: "secondary"
                                        size: "sm"
                                        onClicked: root.vm.openDriverPage()
                                    }

                                    Button {
                                        visible: needsDriver && !isDownloading && queueState !== "queued"
                                        text: root.vm.hardwareRefreshing ? qsTr("Checking…") : qsTr("Check again")
                                        variant: "secondary"
                                        size: "sm"
                                        enabled: !root.vm.hardwareRefreshing && !root.vm.downloadBusy
                                        onClicked: root.vm.refreshHardware()
                                    }

                                    Button {
                                        id: cpuBuildButton
                                        visible: modelData.can_use_cpu === true && !isDownloading && queueState !== "queued"
                                        text: qsTr("Use CPU build")
                                        variant: "secondary"
                                        size: "sm"
                                        enabled: !root.vm.downloadBusy && !root.vm.modelScanBusy
                                        onClicked: {
                                            dialog.returnItem = cpuBuildButton
                                            root.vm.requestPytorchCpuDownload()
                                        }
                                    }

                                    // A queued row has no button of its own: the batch owns it until it finishes.
                                    Button {
                                        id: libraryDownloadButton
                                        visible: !isDownloading && queueState !== "queued" && !needsDriver
                                                 && (modelData.present !== true || canReplace)
                                        text: canReplace ? qsTr("Switch to GPU build") : qsTr("Download")
                                        variant: "secondary"
                                        size: "sm"
                                        enabled: !root.vm.downloadBusy && !root.vm.modelScanBusy
                                        onClicked: {
                                            dialog.returnItem = libraryDownloadButton
                                            root.vm.requestThirdPartyDownload(modelData.component_id)
                                        }
                                    }

                                    Button {
                                        visible: isDownloading
                                        text: qsTr("Cancel")
                                        variant: "secondary"
                                        size: "sm"
                                        onClicked: root.vm.cancelActiveDownload()
                                    }
                                }
                            }
                        }
                    }
                }

                // ----------------------------------------------------------
                // 8. AI assistant
                // ----------------------------------------------------------
                SettingsAssistantSection {
                    visible: root.vm.activeSection === "assistant"
                    width: parent.width
                    vm: root.vm
                }

                // ----------------------------------------------------------
                // 9. Feedback
                // ----------------------------------------------------------
                SettingsFeedbackSection {
                    visible: root.vm.activeSection === "feedback"
                    width: parent.width
                    vm: root.vm
                }

                // ----------------------------------------------------------
                // 10. About
                // ----------------------------------------------------------
                SettingsAboutSection {
                    visible: root.vm.activeSection === "about"
                    width: parent.width
                    vm: root.vm
                }
                }
                }
            }
        }
    }

    // Batch download dialog: covers the page, so it is declared last. Opens from the Batch download
    // button, a row's Download button, or the setup tour; closes itself through the view model.
    DownloadBatchDialog {
        id: dialog
        anchors.fill: parent
        vm: root.vm
        shown: root.vm.downloadDialogOpen
    }

    // In-page document viewer modal for THIRD_PARTY_NOTICES.md / CITATION.cff / LICENSE
    Rectangle {
        visible: root.vm.noticeModalOpen
        anchors.fill: parent
        color: "#590F172A"
        z: 30

        MouseArea {
            anchors.fill: parent
            onClicked: root.vm.closeRepoDocument()
        }

        Card {
            anchors.centerIn: parent
            width: Math.min(820, parent.width - 64)
            title: root.vm.noticeDocumentTitle
            actions: [
                Button {
                    text: qsTr("Copy")
                    variant: "secondary"
                    size: "sm"
                    onClicked: root.vm.copyRepoDocument()
                },
                Button {
                    text: qsTr("Open external")
                    variant: "secondary"
                    size: "sm"
                    onClicked: root.vm.openRepoDocumentExternal()
                },
                Button {
                    text: qsTr("Close")
                    variant: "secondary"
                    size: "sm"
                    onClicked: root.vm.closeRepoDocument()
                }
            ]

            Flickable {
                width: parent.width
                height: Math.min(480, root.height - 200)
                clip: true
                contentWidth: width
                contentHeight: docEdit.contentHeight + 16
                boundsBehavior: Flickable.StopAtBounds

                TextEdit {
                    id: docEdit
                    width: parent.width
                    readOnly: true
                    selectByMouse: true
                    wrapMode: TextEdit.Wrap
                    text: root.vm.noticeDocumentText
                    color: Theme.textPrimary
                    font.family: Theme.fontMono
                    font.pixelSize: Theme.fsCaption
                    selectionColor: Theme.primaryBorder
                    selectedTextColor: Theme.textPrimary
                }
            }
        }
    }
    // The AI assist switch sits in the AI assistant section; this page owns its confirmation.
    Connections {
        target: root.vm
        function onAiAssistChanged() {
            if (root.vm.aiAssistConfirmText !== "")
                aiAssistOffDialog.open()
            else if (aiAssistOffDialog.opened)
                aiAssistOffDialog.close()
        }
    }
    Dialog {
        id: aiAssistOffDialog
        objectName: "aiAssistOffDialog"
        title: qsTr("Turn off AI assist?")
        dialogWidth: 460
        onAccepted: root.vm.confirmAiAssistOff()
        onRejected: root.vm.cancelAiAssistOff()
        Text {
            width: parent.width
            wrapMode: Text.WordWrap
            text: root.vm.aiAssistConfirmText
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsBody
            lineHeight: Theme.lhNormal
        }
        footerContent: [
            Button {
                text: qsTr("Cancel")
                variant: "secondary"
                size: "sm"
                onClicked: aiAssistOffDialog.close()
            },
            Button {
                text: qsTr("Turn off")
                variant: "primary"
                size: "sm"
                onClicked: aiAssistOffDialog.accept()
            }
        ]
    }
}
