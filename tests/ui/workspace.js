// The workspace in a real browser, on made-up data. Run by test_workspace_ui.py.
const {chromium}=require('playwright');const S=process.argv[2];const fs=require('fs');
let P;(async()=>{
 fs.writeFileSync(S+'/w1.csv','Student,Student ID,Parent,Parent Email,Score\nAva Lee,00123,Mia Lee,mia@example.com,91\nAva Lee,00456,Omar Haddad,omar@example.com,78\nNoah Lee,00789,Mia Lee,mia@example.com,85\n');
 fs.writeFileSync(S+'/w2.txt','Meeting note\nAva Lee was absent on Monday.\nCall 512-555-0101 about the <img src=x onerror=alert(1)> form.\n');
 const b=await chromium.launch(), c=await b.newContext({acceptDownloads:true,viewport:{width:1280,height:900},deviceScaleFactor:1,permissions:['clipboard-read','clipboard-write']}), p=await c.newPage();P=p;p.setDefaultTimeout(6000);
 const errs=[];p.on('pageerror',e=>errs.push(String(e)));p.on('console',m=>m.type()==='error'&&errs.push(m.text()));p.on('dialog',d=>{errs.push('DIALOG');d.dismiss()});
 const click=t=>p.getByRole('button',{name:t,exact:true}).first().click();
 const t0=Date.now(),log=x=>console.log(((Date.now()-t0)/1000).toFixed(1),x);
 await p.goto(process.argv[3]+'/');
 await p.getByLabel('User').fill('ann');await p.getByLabel('Password').fill('correct horse battery');await click('[ SIGN IN ]');
 await p.getByText('New private case').waitFor();await p.getByLabel('Label').fill('Term 1');
 await p.locator('input[type=file]').setInputFiles([S+'/w1.csv',S+'/w2.txt']);
 await p.getByText('Who is who').waitFor({timeout:20000});log('review');
 log(await p.locator('.q').first().innerText());
 await p.getByRole('button',{name:/^\[ Ava Lee \(/}).first().click();await p.getByText('Is this one person?').waitFor();await click('[ SAME PERSON ]');await p.getByText('No open questions').waitFor();
 await click('[ UNDO LAST ANSWER ]');await p.getByText('Is this one person?').waitFor();
 await click('[ DIFFERENT PEOPLE ]');await p.getByText('No open questions').waitFor();log('decided');
 for(let i=0;i<2;i++){
  await p.locator('select').first().selectOption({index:i});await p.waitForTimeout(400);
  await click('[ CHECK THIS FILE ]');await p.waitForTimeout(1200);
  const n=await p.locator('text=/^\\[!\\] /').allInnerTexts();log('issues '+n.join('|'));
  
  await click('[ I READ IT - APPROVE ]');await p.getByText('Signed record').first().waitFor();
  if(i===0)await click('1 REVIEW').then(()=>p.waitForTimeout(500));
 }
 const [d]=await Promise.all([p.waitForEvent('download'),click('[ DOWNLOAD ]')]);const f=S+'/w-out.csv';await d.saveAs(f);const out=fs.readFileSync(f,'utf8');log(d.suggestedFilename()+' leak='+/Lee|Haddad|00123|example/.test(out));
 await click('[ COPY A SAFE PROMPT ]');await p.getByText('Copied.').waitFor();
 await click('ANALYZE HERE');await p.locator('textarea').fill('Average score?');await click('[ ASK THE LOCAL MODEL ]');await p.getByText('Calculated by code').waitFor();log((await p.locator('.box.safe').innerText()).replace(/\n/g,' '));
 await p.locator('.box.safe button').first().click();await p.waitForTimeout(500);log('jumped '+await p.locator('.panes').count());
 await click('3 RESTORE');await p.locator('textarea').fill(out+'\n[PERSON_'+'AB12'.repeat(8)+']');await click('[ RESTORE TEXT ]');await p.locator('.private pre').waitFor();log((await p.locator('main').innerText()).includes('Omar Haddad')+' '+(await p.locator('.warn').first().innerText()));
 await p.locator('input[type=file]').setInputFiles(f);await p.getByText('HOLDS REAL NAMES').waitFor();
 const [d2]=await Promise.all([p.waitForEvent('download'),click('[ DOWNLOAD - HOLDS REAL NAMES ]')]);await d2.saveAs(S+'/w-back.csv');log('exact='+(fs.readFileSync(S+'/w-back.csv','utf8').replace(/^\ufeff/,'').replace(/\r/g,'')===fs.readFileSync(S+'/w1.csv','utf8')));
 await click('RECORD');await p.getByText('Audit receipt').waitFor();
 await p.setViewportSize({width:390,height:800});await click('1 REVIEW');await p.locator('.panes').waitFor();
 log('phone overflow '+await p.evaluate(()=>document.documentElement.scrollWidth-innerWidth));
 await p.setViewportSize({width:1280,height:900});await click('[ DARK ]');
 await click('RECORD');await click('[ DELETE THIS CASE ]');await click('[ DELETE ]');await p.getByText('Deleted.',{exact:true}).waitFor();
 await click('[ SIGN OUT ]');await p.getByLabel('User').fill('root');await p.getByLabel('Password').fill('correct horse battery');await click('[ SIGN IN ]');await click('[ ADMIN ]');await p.getByText('Administration').waitFor();
 console.log('errors',errs);await b.close();
})().catch(e=>{console.log('FAIL',String(e).slice(0,600));P.screenshot({path:S+'/w-fail.png'}).then(()=>process.exit(1))});
