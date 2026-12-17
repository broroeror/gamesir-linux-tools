#version 440
// Qt's own vertex shader has no "300 es" version, and both halves must share one:
//   qsb --glsl "300 es,130,150" --hlsl 50 --msl 12 -o patterns.vert.qsb patterns.vert
layout(location=0) in vec4 qt_Vertex;
layout(location=1) in vec2 qt_MultiTexCoord0;
layout(location=0) out vec2 qt_TexCoord0;
layout(std140,binding=0) uniform buf { mat4 qt_Matrix; float qt_Opacity; float kind; float scale_; float seed; vec2 res; vec4 c0; vec4 c1; vec4 c2; vec4 c3; };
void main() { qt_TexCoord0 = qt_MultiTexCoord0; gl_Position = qt_Matrix * qt_Vertex; }
