import QtQuick
import Theme
import components

// Gallery section "controls" (Q2 batch A): sheet sections 1 Buttons and 2 Inputs,
// plus the status-dot row. Every state is forced where a pointer or key press cannot be captured.
Column {
    id: section
    width: parent ? parent.width : 1200
    spacing: Theme.sp4

    // Caption under one sample.
    component Cell: Column {
        id: cell
        property string caption: ""
        default property alias content: slot.data
        spacing: Theme.sp2

        Item {
            id: slot
            width: childrenRect.width
            height: childrenRect.height
        }
        Text {
            text: cell.caption
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
            font.weight: Font.Medium
            color: Theme.textMuted
        }
    }

    // White card (plain Rectangle; Card.qml belongs to another batch).
    component SectionCard: Rectangle {
        id: card
        property string heading: ""
        default property alias content: body.data
        width: parent ? parent.width : 1200
        height: col.implicitHeight + 2 * Theme.sp4
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.borderDefault
        radius: Theme.rLg

        Column {
            id: col
            x: Theme.sp4
            y: Theme.sp4
            width: card.width - 2 * Theme.sp4
            spacing: Theme.sp3

            Text {
                text: card.heading
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsSection
                font.weight: Font.DemiBold
                color: Theme.textPrimary
            }
            Column {
                id: body
                width: parent.width
                spacing: Theme.sp3
            }
        }
    }

    component SubHead: Text {
        font.family: Theme.fontFamily
        font.pixelSize: 11
        font.weight: Font.DemiBold
        font.capitalization: Font.AllUppercase
        color: Theme.textMuted
        topPadding: Theme.sp2
    }

    // ---------------------------------------------------------------- 1 Buttons
    SectionCard {
        heading: "1 · Buttons"

        SubHead { text: "Primary" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "default"; Button { text: "Run analysis"; variant: "primary" } }
            Cell { caption: "hover"; Button { text: "Run analysis"; variant: "primary"; forceHover: true } }
            Cell { caption: "pressed"; Button { text: "Run analysis"; variant: "primary"; forcePressed: true } }
            Cell { caption: "focus"; Button { text: "Run analysis"; variant: "primary"; forceFocus: true } }
            Cell { caption: "disabled"; Button { text: "Run analysis"; variant: "primary"; enabled: false } }
        }

        SubHead { text: "Secondary" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "default"; Button { text: "Preview"; variant: "secondary" } }
            Cell { caption: "hover"; Button { text: "Preview"; variant: "secondary"; forceHover: true } }
            Cell { caption: "pressed"; Button { text: "Preview"; variant: "secondary"; forcePressed: true } }
            Cell { caption: "focus"; Button { text: "Preview"; variant: "secondary"; forceFocus: true } }
            Cell { caption: "disabled"; Button { text: "Preview"; variant: "secondary"; enabled: false } }
        }

        SubHead { text: "Ghost" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "default"; Button { text: "Clear"; variant: "ghost" } }
            Cell { caption: "hover"; Button { text: "Clear"; variant: "ghost"; forceHover: true } }
            Cell { caption: "pressed"; Button { text: "Clear"; variant: "ghost"; forcePressed: true } }
            Cell { caption: "focus"; Button { text: "Clear"; variant: "ghost"; forceFocus: true } }
            Cell { caption: "disabled"; Button { text: "Clear"; variant: "ghost"; enabled: false } }
        }

        SubHead { text: "Danger" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "default"; Button { text: "Delete"; icon: "trash"; variant: "danger" } }
            Cell { caption: "hover"; Button { text: "Delete"; icon: "trash"; variant: "danger"; forceHover: true } }
            Cell { caption: "pressed"; Button { text: "Delete"; icon: "trash"; variant: "danger"; forcePressed: true } }
            Cell { caption: "focus"; Button { text: "Delete"; icon: "trash"; variant: "danger"; forceFocus: true } }
            Cell { caption: "disabled"; Button { text: "Delete"; icon: "trash"; variant: "danger"; enabled: false } }
        }

        SubHead { text: "Sizes" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "sm · 30 px"; Button { text: "Small"; size: "sm"; variant: "primary" } }
            Cell { caption: "md · 36 px"; Button { text: "Default"; variant: "primary" } }
            Cell { caption: "lg · 44 px"; Button { text: "Large"; size: "lg"; variant: "primary" } }
            Cell { caption: "sm secondary"; Button { text: "Small"; size: "sm"; variant: "secondary" } }
            Cell { caption: "lg secondary"; Button { text: "Large"; size: "lg"; variant: "secondary" } }
        }

        SubHead { text: "Icon buttons" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "plain default"; IconButton { icon: "more" } }
            Cell { caption: "plain hover"; IconButton { icon: "more"; forceHover: true } }
            Cell { caption: "plain pressed"; IconButton { icon: "more"; forcePressed: true } }
            Cell { caption: "plain focus"; IconButton { icon: "more"; forceFocus: true } }
            Cell { caption: "plain disabled"; IconButton { icon: "more"; enabled: false } }
            Cell { caption: "checked"; IconButton { icon: "pin"; checkable: true; checked: true; tooltip: qsTr("Pin") } }
        }
        Row {
            spacing: Theme.sp6
            Cell { caption: "bordered default"; IconButton { icon: "edit"; bordered: true } }
            Cell { caption: "bordered hover"; IconButton { icon: "edit"; bordered: true; forceHover: true } }
            Cell { caption: "bordered pressed"; IconButton { icon: "edit"; bordered: true; forcePressed: true } }
            Cell { caption: "bordered focus"; IconButton { icon: "edit"; bordered: true; forceFocus: true } }
            Cell { caption: "bordered disabled"; IconButton { icon: "edit"; bordered: true; enabled: false } }
        }

        SubHead { text: "Loading" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "loading · spinner replaces icon"; Button { text: "Running 42%"; icon: "run"; variant: "primary"; loading: true } }
            Cell { caption: "loading · secondary"; Button { text: "Refreshing"; variant: "secondary"; loading: true } }
        }

        SubHead { text: "Split button" }
        Row {
            spacing: Theme.sp6
            Cell {
                caption: "default"
                SplitButton {
                    width: 260
                    text: "Run · All recordings"
                    icon: "run"
                    menuItems: ["All recordings", "Selected only", "Custom selection…"]
                }
            }
            Cell {
                caption: "hover (main part)"
                SplitButton {
                    width: 260
                    text: "Run · All recordings"
                    icon: "run"
                    forceHover: true
                    menuItems: ["All recordings", "Selected only", "Custom selection…"]
                }
            }
            Cell {
                caption: "disabled (no selection)"
                SplitButton {
                    width: 260
                    text: "Run · Selected"
                    icon: "run"
                    enabled: false
                    menuItems: ["All recordings", "Selected only", "Custom selection…"]
                }
            }
        }
        Item {
            width: 260
            height: 180
            Cell {
                caption: "open menu (chevron)"
                SplitButton {
                    id: openSplit
                    width: 260
                    text: "Run · All recordings"
                    icon: "run"
                    menuItems: ["All recordings", "Selected only", "Custom selection…"]
                    Component.onCompleted: openMenu()
                }
            }
        }
    }

    // ---------------------------------------------------------------- 2 Inputs
    SectionCard {
        heading: "2 · Inputs"

        SubHead { text: "Text input" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "default · placeholder"; Input { width: 200; placeholderText: "e.g. SYNC-4" } }
            Cell { caption: "filled"; Input { width: 200; text: "SYNC-4" } }
            Cell { caption: "hover"; Input { width: 200; text: "SYNC-4"; forceHover: true } }
            Cell { caption: "focus"; Input { width: 200; text: "SYNC-4"; forceFocus: true } }
            Cell { caption: "disabled"; Input { width: 200; text: "SYNC-4"; enabled: false } }
            Cell { caption: "error"; Input { width: 200; text: "sub1"; errorText: qsTr("Name already used in this project") } }
        }

        SubHead { text: "Search input" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "default"; Input { width: 220; search: true; placeholderText: qsTr("Search recordings") } }
            Cell { caption: "focus · typed"; Input { width: 220; search: true; text: "gaze"; forceFocus: true } }
            Cell { caption: "disabled"; Input { width: 220; search: true; placeholderText: qsTr("Search recordings"); enabled: false } }
        }

        SubHead { text: "Select / combo" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "closed"; Select { width: 220; model: ["Cutie · GPU", "XMem · CPU"]; currentIndex: 0 } }
            Cell { caption: "closed · hover"; Select { width: 220; model: ["Cutie · GPU", "XMem · CPU"]; currentIndex: 0; forceHover: true } }
            Cell { caption: "disabled"; Select { width: 220; model: ["Cutie · GPU", "XMem · CPU"]; currentIndex: 0; enabled: false } }
            Cell { caption: "error"; Select { width: 220; model: ["Cutie · GPU", "XMem · CPU"]; placeholderText: qsTr("Choose tracker"); errorText: qsTr("Pick a tracker to run") } }
        }
        Item {
            width: 220
            height: 190
            Cell {
                caption: "open popover · hover row · selected row · disabled row"
                Select {
                    id: openSelect
                    width: 220
                    model: [
                        "Cutie · GPU",
                        "XMem · CPU",
                        { text: "Custom YOLO (not installed)", disabled: true }
                    ]
                    currentIndex: 1
                    Component.onCompleted: openMenu()
                }
            }
        }

        SubHead { text: "Number stepper" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "default"; Stepper { width: 140; value: 480; from: 0; to: 1000; stepSize: 10 } }
            Cell { caption: "disabled"; Stepper { width: 140; value: 480; from: 0; to: 1000; stepSize: 10; enabled: false } }
            Cell { caption: "at minimum"; Stepper { width: 140; value: 0; from: 0; to: 1000; stepSize: 10 } }
        }

        SubHead { text: "Slider" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "default · 14 px knob"; Slider { width: 200; value: 60 } }
            Cell { caption: "hover · 16 px knob"; Slider { width: 200; value: 60; forceHover: true } }
            Cell { caption: "disabled"; Slider { width: 200; value: 60; enabled: false } }
        }

        SubHead { text: "Toggle switch" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "off"; Switch { } }
            Cell { caption: "on"; Switch { checked: true } }
            Cell { caption: "hover (off)"; Switch { forceHover: true } }
            Cell { caption: "focus (off)"; Switch { forceFocus: true } }
            Cell { caption: "focus (on)"; Switch { checked: true; forceFocus: true } }
            Cell { caption: "disabled off"; Switch { enabled: false } }
            Cell { caption: "disabled on"; Switch { checked: true; enabled: false } }
            Cell { caption: "with label"; Switch { checked: true; text: qsTr("Fixations") } }
        }

        SubHead { text: "Checkbox" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "off"; Checkbox { } }
            Cell { caption: "off · hover"; Checkbox { forceHover: true } }
            Cell { caption: "on"; Checkbox { checkState: Qt.Checked } }
            Cell { caption: "indeterminate"; Checkbox { checkState: Qt.PartiallyChecked } }
            Cell { caption: "focus"; Checkbox { forceFocus: true } }
            Cell { caption: "disabled off"; Checkbox { enabled: false } }
            Cell { caption: "disabled on"; Checkbox { checkState: Qt.Checked; enabled: false } }
            Cell { caption: "with label"; Checkbox { checkState: Qt.Checked; text: qsTr("Include blinks") } }
        }

        SubHead { text: "Radio (compact)" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "off"; RadioCard { compact: true; title: "Table" } }
            Cell { caption: "hover"; RadioCard { compact: true; title: "Table"; forceHover: true } }
            Cell { caption: "on"; RadioCard { compact: true; title: "Table"; checked: true } }
            Cell { caption: "focus"; RadioCard { compact: true; title: "Table"; forceFocus: true } }
            Cell { caption: "disabled"; RadioCard { compact: true; title: "Table"; enabled: false } }
        }

        SubHead { text: "Radio cards" }
        Row {
            spacing: Theme.sp2 + 8
            RadioCard { width: 220; checked: true; title: "Cutie"; description: qsTr("GPU · fastest, default"); icon: "cpu" }
            RadioCard { width: 220; forceHover: true; title: "XMem"; description: qsTr("CPU fallback"); icon: "cpu" }
            RadioCard { width: 220; enabled: false; title: "Custom YOLO"; description: qsTr("Not installed"); icon: "cpu" }
        }

        SubHead { text: "Segmented control" }
        Row {
            spacing: Theme.sp6
            Cell { caption: "2 options · selected"; Segmented { model: ["Table", "Chart"]; currentIndex: 0 } }
            Cell { caption: "3 options · selected (speed)"; Segmented { model: ["0.5×", "1×", "2×"]; currentIndex: 1 } }
            Cell { caption: "4 options"; Segmented { model: ["Fix", "Sac", "Blk", "All"]; currentIndex: 0 } }
            Cell { caption: "sm · 4 options"; Segmented { size: "sm"; model: ["Fix", "Sac", "Blk", "All"]; currentIndex: 2 } }
            Cell { caption: "disabled"; Segmented { model: ["Table", "Chart"]; currentIndex: 0; enabled: false } }
        }

        SubHead { text: "Chip toggle" }
        Row {
            spacing: Theme.sp3
            Cell { caption: "off"; Chip { text: qsTr("Fixations") } }
            Cell { caption: "on"; Chip { text: qsTr("Fixations"); icon: "check"; checked: true } }
            Cell { caption: "off · hover"; Chip { text: qsTr("Saccades"); forceHover: true } }
            Cell { caption: "focus"; Chip { text: qsTr("Blinks"); forceFocus: true } }
            Cell { caption: "disabled"; Chip { text: qsTr("AOI · Screen"); enabled: false } }
            Cell { caption: "swatch · on"; Chip { text: qsTr("Fixation"); swatchColor: Theme.dataFixation; checked: true } }
        }

        SubHead { text: "Badges" }
        Row {
            spacing: Theme.sp3
            Badge { tone: "neutral"; text: qsTr("Draft") }
            Badge { tone: "info"; text: qsTr("Queued") }
            Badge { tone: "success"; text: qsTr("Complete"); icon: "check-circle" }
            Badge { tone: "warning"; text: qsTr("Check AOI"); icon: "alert" }
            Badge { tone: "danger"; text: qsTr("Failed"); icon: "alert" }
        }

        SubHead { text: "Status dots" }
        Row {
            spacing: Theme.sp6
            Cell {
                caption: "none"
                Row { spacing: 6; StatusDot { status: "none" } }
            }
            Cell {
                caption: "ready"
                Row { spacing: 6; StatusDot { status: "ready" } }
            }
            Cell {
                caption: "running (halo)"
                Row { spacing: 6; StatusDot { status: "running" } }
            }
            Cell {
                caption: "done"
                Row { spacing: 6; StatusDot { status: "done" } }
            }
            Cell {
                caption: "attention"
                Row { spacing: 6; StatusDot { status: "attention" } }
            }
            Cell {
                caption: "error"
                Row { spacing: 6; StatusDot { status: "error" } }
            }
            Cell {
                caption: "hover · tooltip with state name"
                Row { spacing: 6; StatusDot { status: "running"; forceHover: true } }
            }
        }

        SubHead { text: "Tooltip" }
        Item {
            width: 200
            height: 64
            IconButton {
                id: tipTarget
                x: 84
                y: 32
                icon: "info"
            }
            Tooltip {
                parent: tipTarget.parent
                target: tipTarget
                text: qsTr("Fit to window")
                shown: true
            }
        }
    }
}
