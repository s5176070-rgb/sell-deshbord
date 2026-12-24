(function renderPremarket(){
  const pm=data.premarket;
  const signed=value=>value==null?'—':`${value>0?'+':''}${fmt(value,2)}%`;
  const quoteTime=value=>value?new Date(value).toLocaleString('he-IL',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit',timeZone:'Asia/Jerusalem'}):'לא זמין';
  if(!pm){
    $('pm-session').textContent='לא זמין';
    $('pm-fresh').textContent='לא התקבל ציטוט עדכני';
    $('pm-history-title').textContent='הקשר היסטורי אינו זמין כרגע';
    return;
  }
  // The page is built once and stays open for a day, so the quote's age is
  // worked out when it is read and not when it was written.
  const age=Math.max(0,Math.floor((Date.now()-Math.max(Date.parse(pm.es?.at),Date.parse(pm.spy?.at)))/60000));
  const ago=age<90?`${fmt(age,0)} דקות`:age<2880?`${fmt(age/60,0)} שעות`:`${fmt(age/1440,0)} ימים`;
  $('pm-session').textContent=pm.session||'לא ידוע';
  $('pm-spy-title').textContent=`SPY · ${pm.session||''}`;
  $('pm-fresh').textContent=age>30?`ציטוט ישן · לפני ${ago}`:`עודכן לפני ${ago}`;
  $('pm-fresh').classList.toggle('stale',age>30);
  for(const [key,id] of [['es','pm-es'],['spy','pm-spy']]){
    const value=pm[key]?.change_pct,el=$(id);el.textContent=signed(value);
    el.classList.toggle('up',value>0);el.classList.toggle('down',value<0);
    $(id+'-at').textContent=`${quoteTime(pm[key]?.at)} · שעון ישראל`;
  }
  const h=pm.session==='פרימרקט'?pm.historical:null;
  if(h){
    $('pm-history-title').textContent=h.label;
    $('pm-days').textContent=fmt(h.days,0);
    $('pm-same-day').textContent=fmt(h.same_day_drop_pct)+'%';
    $('pm-next20').textContent=fmt(h.drawdown_20d_pct)+'%';
  }else $('pm-history-title').textContent='אין עדיין פער פתיחה: הציטוט אינו מלפני הפתיחה, ולכן אין השוואה להיסטוריה';
  $('pm-source').textContent=`מקור: ${pm.source||'לא זמין'}`;
})();
