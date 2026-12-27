/* Hardware rendering, linked only into the cores that ask for it. The page
 * passes its canvas (or an OffscreenCanvas in a worker) as Module.canvas. */
#include <stdbool.h>

#include <emscripten.h>
#include <emscripten/html5.h>

#include <libretro.h>

static struct retro_hw_render_callback render;

/* No antialiasing or alpha: the core draws a finished frame. */
EM_JS(int, create_context, (void), {
	const canvas = Module["canvas"];
	if (!canvas) return 0;
	const context = GL.createContext(canvas, {
		majorVersion: 2,
		minorVersion: 0,
		alpha: false,
		depth: true,
		stencil: false,
		antialias: false,
		powerPreference: "high-performance",
	});
	return context && GL.makeContextCurrent(context) ? context : 0;
});

static uintptr_t current_framebuffer(void) { return 0; }

static retro_proc_address_t proc_address(const char *name)
{
	return (retro_proc_address_t)emscripten_webgl_get_proc_address(name);
}

bool nc_gl_request(void *data)
{
	struct retro_hw_render_callback *wanted = data;

	if (wanted->context_type != RETRO_HW_CONTEXT_OPENGLES3 &&
	    wanted->context_type != RETRO_HW_CONTEXT_OPENGLES_VERSION)
		return false;
	wanted->get_current_framebuffer = current_framebuffer;
	wanted->get_proc_address = proc_address;
	render = *wanted;
	return true;
}

bool nc_gl_start(void)
{
	if (!render.context_reset)
		return true;
	if (!create_context())
		return false;
	render.context_reset();
	return true;
}
