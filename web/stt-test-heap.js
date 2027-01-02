// For /stt-test only, imported ahead of one of the app's workers: keeps hold of the WebAssembly memories that worker
// creates, so that the page can ask how large they are. The browser's own measurement
// (measureUserAgentSpecificMemory) did not answer while a model's threads were running.
const memories = [];
const Memory = WebAssembly.Memory;
WebAssembly.Memory = class extends Memory {
  constructor(descriptor) { super(descriptor); memories.push(this); }
};
self.addEventListener('message', ({ data }) => {
  if (!data || data.type !== 'heap') return;          // the app's worker ignores this type
  const bytes = memories.reduce((sum, m) => sum + m.buffer.byteLength, 0);
  self.postMessage({ id: data.id, type: 'done', heap_mb: Math.round(bytes / 1e6) });
});
