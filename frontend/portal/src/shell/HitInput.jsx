import React, { useRef } from 'react';
import { Input } from '@lesur-ai/hivemind-ui';

// Keep the catalogue paint while the enclosing region provides the 44px target.
export function HitInput({ ref: forwarded, ...props }) {
  const input = useRef(null);
  const attach = node => {
    input.current = node;
    if (typeof forwarded === 'function') forwarded(node); else if (forwarded) forwarded.current = node;
  };
  return <div className="hm-input-hit" data-hit-region=""
    onMouseDown={event => { if (event.target === event.currentTarget) { event.preventDefault(); input.current?.focus(); } }}>
    <Input {...props} ref={attach} />
  </div>;
}
