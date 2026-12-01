import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Banner, Button, Card, Dialog, DialogClose, Input, Spinner } from '@lesur-ai/hivemind-ui';
import '@lesur-ai/hivemind-ui/styles-external.css';
import './probe.css';

// A delivery witness only: no session, transport, API, router or storage owner.
function Probe() {
  const [dark, setDark] = useState(false);
  const [name, setName] = useState('A space with a deliberately long identifier');
  const [state, setState] = useState('empty');
  function changeTheme() {
    document.documentElement.dataset.hmTheme = dark ? 'light' : 'dark';
    setDark(!dark);
  }
  return <main className="probe">
    <header>
      <p>Hivemind / component delivery</p>
      <h1>Compiled design-system probe</h1>
      <p><em>Instrument Sans, normal and italic.</em></p>
      <Banner title="Integration probe" status="information">
        This isolated build is not a Portal screen. Legacy remains the default.
      </Banner>
    </header>
    <div className="probe-actions">
      <Button onClick={changeTheme} aria-pressed={dark}>Dark theme</Button>
      <Dialog title="Same-origin component" description="A Base UI portal with keyboard focus containment."
        trigger={<Button variant="secondary">Open dialog</Button>}
        footer={<DialogClose>Close probe</DialogClose>}>
        <p>{name}</p>
      </Dialog>
    </div>
    <Card title="Safe text and component states" headingLevel={2}>
      <label htmlFor="probe-name">Untrusted display name</label>
      <Input id="probe-name" value={name} onChange={event => setName(event.target.value)} />
      <p data-probe="text">{name}</p>
      <label htmlFor="probe-state">Illustrated state (no live data)</label>
      <select id="probe-state" value={state} onChange={event => setState(event.target.value)}>
        {['loading', 'empty', 'error', 'stale', 'partial', 'unauthorized'].map(value =>
          <option key={value} value={value}>{value}</option>)}
      </select>
      <section aria-live="polite" aria-label="Illustrated state">
        {state === 'loading' && <Spinner />}
        <p data-probe="state">{state}: illustrative component state; no request was made.</p>
      </section>
      <p>Identifier: <code>space-0000000123</code></p>
      <p>Timestamp style: <time dateTime="2026-10-23T12:34:56Z">2026-10-23 12:34 UTC+00:00</time></p>
    </Card>
  </main>;
}

createRoot(document.getElementById('portal-probe')).render(<Probe />);
