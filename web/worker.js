// Runs the Equilibra Python package inside the browser, off the main thread.

const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/";
const MODULES = ["__init__.py", "sim.py", "balancers.py", "session.py"];

async function boot() {
  const { loadPyodide } = await import(`${PYODIDE}pyodide.mjs`);
  const python = await loadPyodide({ indexURL: PYODIDE });
  await python.loadPackage("numpy");
  python.FS.mkdirTree("equilibra");
  for (const name of MODULES) {
    const response = await fetch(`equilibra/${name}`);
    if (!response.ok) throw new Error(`could not load equilibra/${name} (${response.status})`);
    python.FS.writeFile(`equilibra/${name}`, await response.text());
  }
  return python.runPython("from equilibra.session import Session\nSession()");
}

const ready = boot();
ready.then(() => postMessage({ ready: true }), (error) => postMessage({ failed: String(error.message ?? error) }));

onmessage = async ({ data }) => {
  try {
    const session = await ready;
    postMessage({ id: data.id, reply: JSON.parse(session.handle_json(JSON.stringify(data.command))) });
  } catch (error) {
    postMessage({ id: data.id, reply: { ok: false, error: String(error.message ?? error) } });
  }
};
