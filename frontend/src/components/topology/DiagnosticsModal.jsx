import { useCallback, useEffect, useRef, useState } from 'react'
import { Activity, Copy, Route, RotateCw } from 'lucide-react'
import { Modal, Button, useToast } from '../ui'

/**
 * Runs ping or traceroute against a device from the NMS server and shows the
 * tool's own output as it is printed, like a terminal: every reply, every
 * hop and the closing statistics, not only "reachable / unreachable".
 *
 * The server streams plain text; its last line is "\x1eEXIT <code>", which is
 * stripped from the output and turned into the result badge.
 */

// Built from the character code: a control character in a regex literal is easy to misread.
const EXIT_RE = new RegExp(`${String.fromCharCode(30)}EXIT (-?\\d+)\\n?$`)

const TOOLS = {
  ping: { title: 'Ping', icon: Activity, running: 'Pinging' },
  traceroute: { title: 'Trace route', icon: Route, running: 'Tracing the route to' },
}

/* What the exit code means, in words. ping exits 1 when no reply came back,
   2 on other errors; traceroute exits non-zero only when it could not run. */
function outcome(tool, code, output, ip) {
  if (code === null) return null
  if (tool === 'ping') {
    if (code === 0) {
      const loss = output.match(/(\d+(?:\.\d+)?)% packet loss/)
      return loss && Number(loss[1]) > 0
        ? { tone: 'warning', text: `Reachable, ${loss[1]}% packet loss` }
        : { tone: 'success', text: 'Reachable, no packet loss' }
    }
    return code === 1
      ? { tone: 'danger', text: 'No reply' }
      : { tone: 'danger', text: `Ping failed (exit code ${code})` }
  }
  if (code !== 0) return { tone: 'danger', text: `Trace route failed (exit code ${code})` }
  // Hop lines start with the hop number; the last one names the target when
  // the trace got there. traceroute exits 0 either way.
  const hops = output.split('\n').filter((l) => /^\s*\d+\s/.test(l))
  const last = hops[hops.length - 1] || ''
  const n = Number(last.trim().split(/\s+/)[0])
  return last.split(/\s+/).includes(ip)
    ? { tone: 'success', text: `Reached ${ip} in ${n} hop${n === 1 ? '' : 's'}` }
    : { tone: 'danger', text: `Did not reach ${ip} within ${n || 30} hops` }
}

export default function DiagnosticsModal({ device, tool, onClose }) {
  const toast = useToast()
  const [output, setOutput] = useState('')
  const [exitCode, setExitCode] = useState(null)
  // A fresh component per run (the canvas keys it), so it starts running.
  const [running, setRunning] = useState(true)
  const [error, setError] = useState(null)
  const abortRef = useRef(null)
  const preRef = useRef(null)
  const meta = TOOLS[tool]

  /* Streams one run. Sets state only after awaiting, so it can be started
     from the mount effect; `run` below resets the window for Run again. */
  const stream = useCallback(async () => {
    abortRef.current?.abort()
    const ctrl = new AbortController()
    abortRef.current = ctrl
    let text = ''
    try {
      const res = await fetch(`/api/devices/${device.id}/diagnostics/${tool}`, {
        headers: { Authorization: `Bearer ${localStorage.getItem('nms_token') || ''}` },
        signal: ctrl.signal,
      })
      if (!res.ok) {
        let detail = `The server answered ${res.status}`
        try { detail = (await res.json()).detail || detail } catch { /* not JSON */ }
        if (res.status === 401) { window.location.href = '/login'; return }
        throw new Error(detail)
      }
      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        text += decoder.decode(value, { stream: true })
        setOutput(text.replace(EXIT_RE, ''))
      }
      const m = text.match(EXIT_RE)
      if (m) setExitCode(Number(m[1]))
      else setError('The connection ended before the command finished.')
      setOutput(text.replace(EXIT_RE, ''))
    } catch (err) {
      if (err.name !== 'AbortError') setError(err.message || 'Could not run the command')
    } finally {
      if (abortRef.current === ctrl) setRunning(false)
    }
  }, [device.id, tool])

  const run = () => {
    setOutput('')
    setExitCode(null)
    setError(null)
    setRunning(true)
    stream()
  }

  // Starts on open; closing the dialog aborts the request, and the server
  // then stops the command.
  useEffect(() => {
    // stream() sets state only after its first await (the fetch), never
    // synchronously, which this rule cannot see through an async call.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    stream()
    return () => abortRef.current?.abort()
  }, [stream])

  // Follow the output as it grows, like a terminal.
  useEffect(() => {
    const el = preRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [output])

  const result = outcome(tool, exitCode, output, device.ip_address)

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(output)
      toast.success('Copied', 'The output is on your clipboard.')
    } catch {
      toast.error('Could not copy', 'Select the text and copy it instead.')
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      size="lg"
      icon={meta.icon}
      title={`${meta.title} ${device.ip_address}`}
      description={`Run from the NMS server${device.display_name || device.hostname ? ` to ${device.display_name || device.hostname}` : ''}.`}
      footer={(
        <>
          <span className="diag-status mr-auto" aria-live="polite">
            {running && <><span className="diag-dot is-running" />{meta.running} {device.ip_address}…</>}
            {!running && result && <><span className={`diag-dot is-${result.tone}`} />{result.text}</>}
            {!running && error && <><span className="diag-dot is-danger" />{error}</>}
          </span>
          <Button variant="ghost" icon={Copy} onClick={copy} disabled={!output}>Copy</Button>
          <Button variant="secondary" icon={RotateCw} onClick={run} disabled={running}>Run again</Button>
          <Button onClick={onClose}>Close</Button>
        </>
      )}
    >
      <pre ref={preRef} className="diag-output" tabIndex={0} aria-label={`${meta.title} output`}>
        {output || (running ? 'Starting…' : '')}
        {running && <span className="diag-cursor" aria-hidden="true" />}
      </pre>
    </Modal>
  )
}
