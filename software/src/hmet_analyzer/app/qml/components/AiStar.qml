import QtQuick
import QtQuick.Shapes

// Four-point coloured star: the mark of AI assist (top-bar ask field and bubble).
// The only multi-colour icon in the app; everything else uses the single accent.
Item {
    id: root

    property real size: 18
    readonly property real k: size / 24

    width: size
    height: size

    Shape {
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer

        ShapePath {
            strokeWidth: 0
            strokeColor: "transparent"
            fillGradient: LinearGradient {
                x1: 0; y1: 0
                x2: root.size; y2: root.size
                GradientStop { position: 0.0; color: "#4F7BF7" }
                GradientStop { position: 0.45; color: "#9B6CF0" }
                GradientStop { position: 0.75; color: "#F0679E" }
                GradientStop { position: 1.0; color: "#F2A541" }
            }
            // Same outline as the mockup (24-unit box, scaled by k): concave sides meeting at four tips.
            startX: 12 * root.k; startY: 1.5 * root.k
            PathQuad { controlX: 12.5 * root.k; controlY: 11.5 * root.k; x: 22.5 * root.k; y: 12 * root.k }
            PathQuad { controlX: 12.5 * root.k; controlY: 12.5 * root.k; x: 12 * root.k; y: 22.5 * root.k }
            PathQuad { controlX: 11.5 * root.k; controlY: 12.5 * root.k; x: 1.5 * root.k; y: 12 * root.k }
            PathQuad { controlX: 11.5 * root.k; controlY: 11.5 * root.k; x: 12 * root.k; y: 1.5 * root.k }
        }
    }
}
