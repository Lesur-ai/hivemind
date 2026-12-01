import React from 'react';
import { BrainIcon, DatabaseIcon, Icon, Lozenge, PreviewCard } from '@lesur-ai/hivemind-ui';
import { serviceSeverity, healthIsFresh } from './health.js';

const tones = { ok: 'success', warn: 'warning', error: 'danger', neutral: 'neutral' };
const words = { ok: 'Available', warning: 'Warning', error: 'Unavailable' };
const text = value => typeof value === 'string' && value.trim() ? value : null;
const latency = value => typeof value === 'number' && Number.isFinite(value) && value >= 0 ? `${value} ms` : 'Latency unavailable';

function Service({ title, icon, value = {}, identity, detail }) {
  const status = value?.status;
  return <section className="hm-health-service">
    <div className="hm-health-service-heading"><Icon icon={icon} size="sm" /><strong>{title}</strong>
      <Lozenge status={tones[serviceSeverity(status)]}>{Object.hasOwn(words, status) ? words[status] : 'Unknown'}</Lozenge>
    </div>
    <div className="hm-health-service-details">{identity ? <span>{identity}</span> : null}
      {detail ? <span className="hm-shell-muted">{detail}</span> : null}
      <span className="hm-health-latency">{latency(value?.latency_ms)}</span>
    </div>
  </section>;
}

// A read-only view of the shared heartbeat. Opening never requests or probes.
export function ServiceHealth({ health, trigger }) {
  const result = health.result;
  const fresh = healthIsFresh(result);
  const services = fresh ? result.services || {} : {};
  const inference = services.llmaas || {};
  const chat = inference.chat || inference;
  const embedding = inference.embedding || {};
  const chatDetails = chat.configured === false ? {} : chat;
  const embeddingDetails = embedding.configured === false ? {} : embedding;
  const dimensions = Number.isSafeInteger(embeddingDetails.expected_dimensions) && embeddingDetails.expected_dimensions > 0
    ? `${embeddingDetails.expected_dimensions.toLocaleString('en-US')} dimensions` : null;
  const stale = result?.freshness === 'stale' || result?.freshness === 'fresh' && !fresh;
  return <PreviewCard trigger={trigger} side="bottom" align="start" delay={0}>
    <div className="hm-health-preview">
      <div><strong>Service availability</strong>
        <p className="hm-shell-muted">{health.checkedAt ? `Last check · ${health.checkedAt}` : 'Waiting for first check'}</p>
      </div>
      {!fresh ? <Lozenge status="warning">{stale ? 'Check expired' : 'Health unavailable'}</Lozenge> : null}
      <div className="hm-health-services">
        <Service title="Storage" icon={DatabaseIcon} value={services.s3}
          identity={text(services.s3?.bucket) || 'Bucket unavailable'} detail="Storage availability" />
        <Service title="Chat" icon={BrainIcon} value={chat}
          identity={text(chatDetails.configured_model) || text(chatDetails.model)}
          detail={text(chatDetails.provider_id)} />
        <Service title="Embedding" icon={BrainIcon} value={embedding}
          identity={text(embeddingDetails.configured_model)}
          detail={[text(embeddingDetails.provider_id), dimensions].filter(Boolean).join(' · ')} />
      </div>
      <p className="hm-shell-muted hm-health-footnote">These times show how quickly each service responds to a health check.</p>
    </div>
  </PreviewCard>;
}
