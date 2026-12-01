import React, {useLayoutEffect, useRef} from 'react';
import {Banner, Button, Dialog, DialogClose, Field, Link, Select, useToast} from '@lesur-ai/hivemind-ui';
import {attachDashboardToast} from './session.js';
const statuses={ok:'success',warn:'warning',error:'danger',neutral:'neutral'};
function Launcher({view}) {
  const message=useRef(null);
  useLayoutEffect(()=>{if(view?.phase==='unconfirmed')message.current?.focus();},[view?.phase]);
  return <Dialog title={view?.title||'Start a consolidation'} open={!!view} onOpenChange={open=>{if(!open)view?.dismiss();}}
    footer={view?.phase==='form'?<><DialogClose>Cancel</DialogClose><Button id="modalConfirmBtn" variant="primary" disabled={view.submitting||view.confirmDisabled} onClick={()=>{void view.submit();}}>{view.submitting?'Working…':view.confirmLabel}</Button></>:<DialogClose>Close</DialogClose>}>
    <div className="hm-dashboard-detail">
      {view?.phase==='form'?<div id="portalConsolidationForm" className="hm-dashboard-body">
        <Field label="Space" disabled={view.spaceDisabled||view.submitting}><Select name="consolidation-space" value={view.space} placeholder="Select a space" options={[{value:'',label:'Select a space'},...view.spaces.map(value=>({value,label:value}))]} onValueChange={value=>{if(value!==null)view.change('space',value);}} /></Field>
        <Field label="Notes to consolidate" disabled={view.scopeDisabled||view.submitting} description={view.canManage?undefined:'All agents requires manage or admin permission.'}><Select name="consolidation-scope" value={view.scope} options={[{value:'mine',label:'My notes'},{value:'all',label:'All agents',disabled:!view.canManage}]} onValueChange={value=>{if(value!==null)view.change('scope',value);}} /></Field>
        <p id="portalConsolidationSummary">{view.summary}</p>
        {view.error?<Banner status="danger" title="Consolidation was not started">{view.error}</Banner>:null}
      </div>:view?.phase==='unconfirmed'?<div ref={message} tabIndex={-1} className="hm-dashboard-body"><Banner status="warning" title="Check the jobs before trying again">{view.message}</Banner><p><Link href={`#/spaces/${encodeURIComponent(view.spaceId)}/consolidation`} onClick={view.dismiss}>View jobs</Link> before starting another consolidation.</p></div>:view?.phase==='unavailable'?<Banner status="warning" title="Not available">{view.message}</Banner>:null}
    </div>
  </Dialog>;
}
// Dismiss only notices already present when a dialog or drawer opens. Notices
// produced by actions inside it must remain visible and announced.
export function DashboardFeedback({state}) {
  const toast=useToast();
  useLayoutEffect(()=>{
    let open = new Map();
    const remounting = new Map();
    const sync = () => {
      const hash = location.hash;
      const epoch = typeof AdminRouter === 'undefined' ? undefined : AdminRouter.epoch;
      for (const [slot, previous] of remounting) {
        if (previous.hash !== hash) remounting.delete(slot);
      }
      const next = new Map([...document.querySelectorAll('[data-slot="dialog-popup"][data-open], [data-slot="drawer-popup"][data-open]')]
        .map(node => [node.dataset.slot, node]));
      for (const [slot, previous] of open) {
        if (!next.has(slot)) {
          if (previous.hash === hash && previous.epoch !== epoch) remounting.set(slot, previous);
          else remounting.delete(slot);
        }
      }
      const updated = new Map();
      for (const [slot, node] of next) {
        const previous = open.get(slot) || remounting.get(slot);
        if (previous?.node === node) updated.set(slot, previous);
        else {
          // Repainting the same route can replace its still-open drawer. It is
          // not a new user opening and must not erase the action's result.
          const isRemount = previous && previous.hash === hash && previous.epoch !== epoch;
          if (!isRemount) toast.close();
          updated.set(slot, {node, hash, epoch});
        }
        remounting.delete(slot);
      }
      open = updated;
    };
    const observer = new MutationObserver(sync);
    observer.observe(document.body, {subtree:true, childList:true, attributes:true, attributeFilter:['data-open']});
    sync();
    const detach = attachDashboardToast((kind,message)=>{
      // Process an opening synchronously before adding an in-dialog result;
      // the observer may otherwise run after this result is emitted.
      sync();
      toast.add({title:message,status:statuses[kind]||'success',timeout:kind==='error'?0:5000});
      return true;
    });
    return ()=>{ observer.disconnect(); detach(); };
  },[]);
  return <Launcher view={state.launcherView}/>;
}
