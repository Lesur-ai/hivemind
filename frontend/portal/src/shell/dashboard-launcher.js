// Typed presentation port for the shared host launcher. This module performs no
// validation, transport or permissions decisions; the host owns those. Property
// controls preserve the native fallback's binding contract without React/DOM races.
export function createDashboardLauncher({ publish, current }) {
  let view = null, controls, listeners, confirm, active = true;
  const update = patch => {
    view = { ...view, ...patch };
    if (active && current()) publish({ ...view, change, submit, dismiss });
  };
  const isActive = () => active && current();
  function dismiss() { if (!isActive()) return; active = false; publish(null); }
  function change(name, value) {
    if (!isActive() || view.phase !== 'form' || controls[name]?.disabled) return;
    controls[name].value = value;
    for (const fn of listeners[name] || []) fn();
  }
  async function submit() {
    if (!isActive() || view.phase !== 'form' || view.submitting || controls.confirm.disabled) return;
    const saved = controls.confirm.textContent;
    update({ submitting:true });
    try { await confirm(); }
    finally { if (isActive() && view.phase === 'form') update({ submitting:false, confirmLabel:saved }); }
  }
  const control = (name, key, initial) => {
    let value = initial;
    return { get [name]() { return value; }, set [name](next) { value = next; update({ [key]:next }); } };
  };
  const field = (name, initial) => Object.defineProperties({
    addEventListener(type, fn) { if(type === 'change') (listeners[name] ||= []).push(fn); },
  }, {
    value: Object.getOwnPropertyDescriptor(control('value',name,initial),'value'),
    disabled: Object.getOwnPropertyDescriptor(control('disabled',`${name}Disabled`,false),'disabled'),
  });
  return {
    active: isActive,
    show({ title, spaces, canManage, onConfirm, message, spaceId, unavailable }) {
      if (!isActive()) return;
      confirm = onConfirm;
      if(message !== undefined) { update({phase:unavailable ? 'unavailable' : 'unconfirmed',title,message,spaceId,submitting:false}); return; }
      listeners = {};
      controls = {
        form: {}, space:field('space',''), scope:field('scope','mine'),
        summary:control('textContent','summary',''), confirm:Object.defineProperties({}, {
          textContent:Object.getOwnPropertyDescriptor(control('textContent','confirmLabel','Start a consolidation'),'textContent'),
          disabled:Object.getOwnPropertyDescriptor(control('disabled','confirmDisabled',false),'disabled'),
        }),
      };
      view = {phase:'form',title,spaces,canManage,space:'',scope:'mine',summary:'',error:'',confirmLabel:'Start a consolidation',confirmDisabled:false,submitting:false};
      update({});
    },
    control(name) { return controls?.[name]; },
    error(message) { if(isActive())update({error:message}); },
    close:dismiss,
  };
}
