import { durationToken } from '../lib/duration.mjs'

// A small, local WebGL renderer: one rounded mesh, rearranged into six forms.
// The illustration carries no product state. Its HTML/SVG equivalent remains
// visible if WebGL is unavailable or its context is lost.
type Stone = { position: number[]; rotation: number[]; scale: number[]; color: number[] }
const count = 36
const tau = Math.PI * 2
const coral = [.91, .416, .169]
const pearl = [.373, .769, .722]

function form(mode: number): Stone[] {
  return Array.from({ length: count }, (_, i) => {
    const a = i / count * tau
    let position = [Math.cos(a) * 1.7, Math.sin(a) * 1.7, 0]
    let rotation = [0, 0, a]
    let scale = [.33, .135, .36 + .2 * (1 + Math.sin(a * 3))]
    if (mode === 1) {
      const group = Math.floor(i / 12), b = i % 12 / 12 * tau
      const centers = [[-1.05, .75, .15], [1.05, .75, -.25], [0, -1.05, .35]]
      position = [centers[group][0] + Math.cos(b) * .79, centers[group][1] + Math.sin(b) * .79, centers[group][2]]
      rotation = [.15 * group, 0, b]
      scale = [.22, .18, .35]
    } else if (mode === 2) {
      const b = a * 1.65
      position = [Math.cos(b) * 1.2, (i / (count - 1) - .5) * 3.6, Math.sin(b) * 1.2]
      rotation = [0, -b, .1]
      scale = [.46, .12, .42]
    } else if (mode === 3) {
      // Rounded shield outline: broad shoulders, a single lower point.
      const y = Math.cos(a)
      position = [Math.sin(a) * (y < 0 ? 1.55 + y * .55 : 1.55), y * 1.8, 0]
      rotation = [0, 0, a]
      scale = [.34, .15, .52]
    } else if (mode === 4) {
      const level = Math.floor(i / 9), row = Math.floor(i % 9 / 3), col = i % 3
      position = [(col - 1) * .96, (level - 1.5) * .82, (row - 1) * .96]
      rotation = [0, (level - 1.5) * .12, 0]
      scale = [.43, .17, .43]
    } else if (mode === 5) {
      const arm = Math.floor(i / 6), step = i % 6, distance = .4 + step * .29
      const axis = Math.floor(arm / 2), sign = arm % 2 ? -1 : 1
      position = [0, 0, 0]
      position[axis] = distance * sign
      rotation = [axis === 2 ? Math.PI / 2 : 0, 0, axis === 0 ? Math.PI / 2 : 0]
      scale = [.47 - step * .018, .125, .47 - step * .018]
    }
    return { position, rotation, scale, color: i % 12 >= 9 ? pearl : coral }
  })
}

function rotationMatrix([x, y, z]: number[]) {
  const cx = Math.cos(x), sx = Math.sin(x), cy = Math.cos(y), sy = Math.sin(y), cz = Math.cos(z), sz = Math.sin(z)
  return new Float32Array([
    cy * cz, cy * sz, -sy,
    sx * sy * cz - cx * sz, sx * sy * sz + cx * cz, sx * cy,
    cx * sy * cz + sx * sz, cx * sy * sz - sx * cz, cx * cy,
  ])
}

function roundedMesh() {
  const data: number[] = [], steps = 8, core = .58, radius = 1 - core
  for (let face = 0; face < 6; face++) {
    const axis = Math.floor(face / 2), sign = face % 2 ? -1 : 1
    const point = (u: number, v: number) => {
      const p = [0, 0, 0]
      p[axis] = sign; p[(axis + 1) % 3] = u; p[(axis + 2) % 3] = v
      const box = p.map(value => Math.max(-core, Math.min(core, value)))
      const normal = p.map((value, i) => value - box[i])
      const length = Math.hypot(...normal)
      normal.forEach((value, i) => { normal[i] = value / length })
      data.push(...box.map((value, i) => value + normal[i] * radius), ...normal)
    }
    for (let x = 0; x < steps; x++) for (let y = 0; y < steps; y++) {
      const u = x / steps * 2 - 1, v = y / steps * 2 - 1, d = 2 / steps
      point(u, v); point(u + d, v); point(u, v + d)
      point(u + d, v); point(u + d, v + d); point(u, v + d)
    }
  }
  return new Float32Array(data)
}

const vertexSource = `
attribute vec3 position;
attribute vec3 normal;
uniform vec3 offset;
uniform vec3 scale;
uniform mat3 rotation;
uniform mat3 view;
uniform float aspect;
varying vec3 vNormal;
varying vec3 vPosition;
void main() {
  vec3 p = view * (rotation * (position * scale) + offset);
  vNormal = normalize(view * rotation * (normal / scale));
  vPosition = p;
  float depth = 9.0 - p.z;
  gl_Position = vec4(p.x * 2.65 / aspect, (p.y + 0.05) * 2.65, depth * 1.02 - 0.2, depth);
}`
const fragmentSource = `
precision mediump float;
uniform vec3 color;
varying vec3 vNormal;
varying vec3 vPosition;
void main() {
  vec3 n = normalize(vNormal);
  vec3 light = normalize(vec3(-3.0, 5.0, 6.0));
  vec3 eye = normalize(vec3(0.0, 0.0, 9.0) - vPosition);
  float diffuse = max(dot(n, light), 0.0);
  float soft = max(dot(n, normalize(vec3(4.0, 1.0, 2.0))), 0.0);
  float spec = pow(max(dot(n, normalize(light + eye)), 0.0), 52.0);
  float rim = pow(1.0 - max(dot(n, eye), 0.0), 3.0);
  vec3 shaded = color * (0.31 + diffuse * 0.7 + soft * 0.12);
  shaded += vec3(1.0, 0.91, 0.77) * spec * 0.65;
  shaded += vec3(0.32, 0.64, 0.63) * rim * 0.21;
  gl_FragColor = vec4(shaded, 1.0);
}`

export function createSculpture(root: HTMLElement) {
  const canvas = root.querySelector<HTMLCanvasElement>('canvas')!
  const gl = canvas.getContext('webgl', { alpha: true, antialias: true, powerPreference: 'low-power' })
  if (!gl) return null
  const shader = (type: number, source: string) => {
    const result = gl.createShader(type)!
    gl.shaderSource(result, source); gl.compileShader(result)
    if (!gl.getShaderParameter(result, gl.COMPILE_STATUS)) { gl.deleteShader(result); return null }
    return result
  }
  const mesh = roundedMesh()
  let uniforms: Record<string, WebGLUniformLocation | null> = {}
  const initialise = () => {
  const vertex = shader(gl.VERTEX_SHADER, vertexSource), fragment = shader(gl.FRAGMENT_SHADER, fragmentSource)
  if (!vertex || !fragment) return null
  const program = gl.createProgram()!
  gl.attachShader(program, vertex); gl.attachShader(program, fragment); gl.linkProgram(program)
  gl.deleteShader(vertex); gl.deleteShader(fragment)
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) { gl.deleteProgram(program); return null }
  gl.useProgram(program)
  const buffer = gl.createBuffer()
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer); gl.bufferData(gl.ARRAY_BUFFER, mesh, gl.STATIC_DRAW)
  for (const [name, offset] of [['position', 0], ['normal', 12]] as const) {
    const location = gl.getAttribLocation(program, name)
    gl.enableVertexAttribArray(location); gl.vertexAttribPointer(location, 3, gl.FLOAT, false, 24, offset)
  }
  uniforms = Object.fromEntries(['offset', 'scale', 'rotation', 'view', 'aspect', 'color'].map(name => [name, gl.getUniformLocation(program, name)]))
  gl.enable(gl.DEPTH_TEST)
  gl.clearColor(0, 0, 0, 0)
    return true
  }
  if (!initialise()) return null
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  const styles = getComputedStyle(root)
  const duration = durationToken(styles, '--dur-sculpture', 1000)
  const orbitDuration = durationToken(styles, '--dur-sculpture-orbit', 18000)
  let stones = form(0), start = stones, target = stones, selected = 0
  let elapsed = duration, orbit = 0, last = 0, frame = 0, visible = false, lost = false
  let pointer = [0, 0], aim = [0, 0]
  const blend = (a: number[], b: number[], t: number) => a.map((value, i) => value + (b[i] - value) * t)

  const draw = () => {
    if (lost) return
    const dpr = Math.min(devicePixelRatio || 1, 1.5)
    const width = Math.round(canvas.clientWidth * dpr), height = Math.round(canvas.clientHeight * dpr)
    if (!width || !height) return
    if (canvas.width !== width || canvas.height !== height) { canvas.width = width; canvas.height = height }
    gl.viewport(0, 0, width, height); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT)
    gl.uniform1f(uniforms.aspect, width / height)
    gl.uniformMatrix3fv(uniforms.view, false, rotationMatrix([-.24 + Math.sin(orbit) * .09 + pointer[1], -.42 + Math.sin(orbit * .7) * .25 + pointer[0], -.13 + orbit * .38]))
    for (const stone of stones) {
      gl.uniform3fv(uniforms.offset, stone.position)
      gl.uniform3fv(uniforms.scale, stone.scale)
      gl.uniform3fv(uniforms.color, stone.color)
      gl.uniformMatrix3fv(uniforms.rotation, false, rotationMatrix(stone.rotation))
      gl.drawArrays(gl.TRIANGLES, 0, mesh.length / 6)
    }
    root.dataset.rendered = 'true'
    root.dataset.form = String(selected)
  }
  const tick = (now: number) => {
    const delta = last ? Math.min(now - last, 50) : 0
    last = now
    elapsed = Math.min(duration, elapsed + delta)
    const progress = 1 - Math.pow(1 - elapsed / duration, 4)
    stones = target.map((stone, i) => ({ position: blend(start[i].position, stone.position, progress), rotation: blend(start[i].rotation, stone.rotation, progress), scale: blend(start[i].scale, stone.scale, progress), color: blend(start[i].color, stone.color, progress) }))
    orbit += delta / orbitDuration * tau
    pointer = blend(pointer, aim, 1 - Math.exp(-delta / 180))
    draw()
    frame = requestAnimationFrame(tick)
  }
  const update = () => {
    cancelAnimationFrame(frame); last = 0
    // No pause control; see VoicePulse.astro. Reduced motion, a lost WebGL
    // context, going off screen and a hidden tab all still stop this.
    root.dataset.motion = lost ? 'idle' : reduced.matches ? 'reduced' : visible && !document.hidden ? 'running' : 'idle'
    if (reduced.matches) { stones = target; elapsed = duration; pointer = [0, 0]; orbit = 0 }
    draw()
    if (!lost && visible && !reduced.matches && !document.hidden) frame = requestAnimationFrame(tick)
  }
  reduced.addEventListener('change', update)
  document.addEventListener('visibilitychange', update)
  new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; update() }, { threshold: .05 }).observe(root)
  new ResizeObserver(draw).observe(canvas)
  root.addEventListener('pointermove', event => {
    if (event.pointerType !== 'mouse' || reduced.matches) return
    const box = root.getBoundingClientRect()
    aim = [((event.clientX - box.left) / box.width - .5) * .35, ((event.clientY - box.top) / box.height - .5) * .2]
  })
  root.addEventListener('pointerleave', () => { aim = [0, 0] })
  canvas.addEventListener('webglcontextlost', event => {
    event.preventDefault()
    lost = true; cancelAnimationFrame(frame); delete root.dataset.rendered; root.dataset.motion = 'idle'
  })
  canvas.addEventListener('webglcontextrestored', () => { lost = !initialise(); update() })
  update()
  return { select(index: number) { selected = index; start = stones; target = form(index); elapsed = 0; update() } }
}
