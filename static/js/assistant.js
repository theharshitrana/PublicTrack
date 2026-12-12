(() => {
'use strict';
const $ = id => document.getElementById(id);
const panel=$('assistant-panel'), launch=$('assistant-open'), input=$('assistant-input'), log=$('assistant-messages');
if(!panel || !launch || !input || !log) return;
let hindi=false;
function toggle(open){panel.hidden=!open;launch.setAttribute('aria-expanded',String(open));if(open)input.focus();else launch.focus();}
function report(){ $('issueForm').scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth',block:'start'});$('title').focus({preventScroll:true});}
function add(message, user=false){const p=document.createElement('p');p.textContent=message;if(user)p.className='user';log.append(p);while(log.children.length>60)log.firstElementChild.remove();log.scrollTop=log.scrollHeight;}
function answer(raw){
 const q=raw.toLowerCase();
 if(/हिंदी|हिन्दी|hindi/.test(q)){hindi=true;return 'नमस्ते! सड़क, पानी, कचरा या स्ट्रीट लाइट की समस्या बताएं। शिकायत दर्ज करने के लिए नक्शे पर स्थान चुनें।';}
 if(/english/.test(q)){hindi=false;return 'English selected. How can I help?';}
 if(/emergency|fire|ambulance|आपातकाल/.test(q))return hindi?'आपातकाल में स्थानीय आपातकालीन सेवा से संपर्क करें। यह ऐप आपातकालीन सेवा नहीं है।':'For an emergency, contact local emergency services directly. PublicTrack is not an emergency dispatch service.';
 if(/status|track|स्थिति/.test(q))return hindi?'नक्शे पर शिकायत देखें। स्थिति फ़िल्टर से Reported, In Progress या Resolved चुनें।':'Use the map and status filter to view Reported, In Progress or Resolved issues. Select a map marker to inspect its details.';
 const categories=[['roads',/pothole|road|सड़क|गड्ढ/],['water',/water|leak|पानी/],['garbage',/garbage|trash|waste|कचरा/],['lighting',/light|लाइट/],['obstructions',/obstruction|blocked|अवरोध/],['safety',/safety|unsafe|सुरक्षा/]];
 const match=categories.find(c=>c[1].test(q));
 if(match){$('category').value=match[0];$('category').dispatchEvent(new Event('change',{bubbles:true}));return hindi?'श्रेणी चुनी गई: '+match[0]+'. स्थान, शीर्षक और विवरण भरकर शिकायत की समीक्षा करें।':'Suggested category: '+match[0]+'. I selected it in the report form. Choose a map location, add a title and description, then review and submit yourself.';}
 if(/report|complaint|शिकायत/.test(q)){toggle(false);report();return hindi?'स्थान चुनें, शीर्षक और विवरण भरें, फिर शिकायत भेजें।':'Choose a location on the map, complete the report form and submit. I have opened the form for you.';}
 return hindi?'मैं शिकायत दर्ज करने, श्रेणी चुनने और स्थिति समझने में मदद कर सकता हूँ।':'I can help with reporting, category suggestions and status filters. Try describing a pothole, water leak or garbage issue.';
}
function send(value){const q=value.trim().slice(0,300);if(!q)return;add(q,true);add(answer(q));input.value='';}
launch.addEventListener('click',()=>toggle(panel.hidden));
$('assistant-close').addEventListener('click',()=>toggle(false));
$('quick-report').addEventListener('click',report);
$('assistant-form').addEventListener('submit',e=>{e.preventDefault();send(input.value);});
panel.querySelectorAll('.assistant-chips button').forEach(b=>b.addEventListener('click',()=>send(b.textContent)));
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!panel.hidden)toggle(false);});
})();