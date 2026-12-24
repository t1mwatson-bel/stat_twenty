const clock = document.querySelector('#clock');
const msk = new Intl.DateTimeFormat('ru-RU', { timeZone:'Europe/Moscow', hour:'2-digit', minute:'2-digit' });
if (clock) setInterval(() => { clock.textContent=msk.format(new Date()); },10000);
for (const el of document.querySelectorAll('[data-auto]')) el.addEventListener('change',()=>el.form.requestSubmit());
const find=document.querySelector('#find');
if (find) find.addEventListener('input',()=>{
  let found=0;
  for (const card of document.querySelectorAll('[data-name]')){
    card.hidden=!card.dataset.name.toLowerCase().includes(find.value.toLowerCase().trim());
    if(!card.hidden) found++;
  }
  document.querySelector('#notfound').hidden=found>0;
});
for (const t of document.querySelectorAll('table')){
  const heads=[...t.querySelectorAll('th')];
  for (const row of t.querySelectorAll('tbody tr')) [...row.children].forEach((cell,i)=>cell.dataset.label=heads[i]?.textContent || '');
}
if(!location.search.includes('mode=archive')) setInterval(()=>{
  if(!document.hidden && !find?.value && !document.querySelector('details[open], input:focus, select:focus') && !window.getSelection().toString()) location.reload();
},location.pathname==='/telegram'?60000:300000);
