"""Local geometric product shots. Only pass numeric uniforms to the GPU."""
from pathlib import Path

MODELS = ("screen", "phone", "compare", "transfer", "payment", "chip", "camera",
          "printer", "servers", "receipt", "handset", "wafer")
VERTEX = """#version 330
void main(){
    gl_Position=vec4(gl_VertexID==1?3.:-1.,gl_VertexID==2?3.:-1.,0.,1.);
}
"""


class Stage:
    def __init__(self, width=1280, height=720):
        import moderngl
        self.ctx = moderngl.create_standalone_context()
        try:
            self.program = self.ctx.program(vertex_shader=VERTEX,
                fragment_shader=Path(__file__).with_suffix(".glsl").read_text(encoding="utf8"))
            self.mesh = self.ctx.vertex_array(self.program, [])
            self.target = self.ctx.simple_framebuffer((width, height))
            self.target.use()
            self.program["resolution"].value = width, height
        except Exception:
            self.ctx.release()
            raise

    def frame(self, model, progress, seed):
        self.program["shot"].value = MODELS.index(model)
        self.program["t"].value = progress
        self.program["seed"].value = float(seed)
        self.mesh.render(vertices=3)
        return self.target.read(components=3)

    def close(self):
        self.mesh.release()
        self.program.release()
        self.target.release()
        self.ctx.release()
