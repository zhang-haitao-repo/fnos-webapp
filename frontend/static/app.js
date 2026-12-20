(function(){
  var obs=new IntersectionObserver(function(es){
    es.forEach(function(e){if(e.isIntersecting){e.target.classList.add("on");obs.unobserve(e.target);}});
  },{threshold:.12});
  document.querySelectorAll(".reveal").forEach(function(x){obs.observe(x);});

  document.querySelectorAll(".bar i").forEach(function(b){
    var w=b.getAttribute("data-w");
    obs.observe(b.parentElement);
    var ob=new IntersectionObserver(function(es){
      es.forEach(function(e){if(e.isIntersecting){b.style.width=w+"%";ob.disconnect();}});
    },{threshold:.5});
    ob.observe(b);
  });

  var mask=document.getElementById("modal"),tabL=document.getElementById("tab-login"),tabR=document.getElementById("tab-reg");
  var lastFocus=null;
  window.openAuth=function(mode){
    lastFocus=document.activeElement;
    mask.classList.add("open");
    (mode==="reg"?tabR:tabL).click();
    document.getElementById("auth-email").focus();
  };
  window.closeAuth=function(){
    mask.classList.remove("open");
    if(lastFocus&&lastFocus.focus)lastFocus.focus();
  };
  mask.addEventListener("click",function(e){if(e.target===mask)closeAuth();});
  document.addEventListener("keydown",function(e){if(e.key==="Escape")closeAuth();});

  var cur="login";
  function setTab(t){
    cur=t;
    tabL.classList.toggle("active",t==="login");
    tabR.classList.toggle("active",t==="reg");
    tabL.setAttribute("aria-selected",t==="login"?"true":"false");
    tabR.setAttribute("aria-selected",t==="reg"?"true":"false");
    tabL.tabIndex=t==="login"?0:-1;
    tabR.tabIndex=t==="reg"?0:-1;
    document.getElementById("auth-fields").setAttribute("aria-labelledby",t==="login"?"tab-login":"tab-reg");
    document.getElementById("pw-group").style.display="block";
    document.getElementById("code-group").style.display=t==="reg"?"block":"none";
    document.getElementById("auth-submit").textContent=t==="login"?"登录":"注册";
    document.getElementById("modal-title").textContent=t==="login"?"欢迎回来":"创建账号";
    document.getElementById("modal-sub").textContent=t==="login"?"登录以访问会员专属内容":"用邮箱验证码注册一个新账号";
    clearMsg();
  }
  tabL.addEventListener("click",function(){setTab("login");});
  tabR.addEventListener("click",function(){setTab("reg");});
  [tabL,tabR].forEach(function(tab,idx,arr){
    tab.addEventListener("keydown",function(e){
      if(e.key!=="ArrowLeft"&&e.key!=="ArrowRight"&&e.key!=="Home"&&e.key!=="End")return;
      e.preventDefault();
      var next=e.key==="Home"?arr[0]:e.key==="End"?arr[arr.length-1]:arr[idx===0?1:0];
      next.click();next.focus();
    });
  });

  function clearMsg(){var m=document.getElementById("auth-msg");m.className="msg";m.textContent="";}
  function showMsg(text,ok){var m=document.getElementById("auth-msg");m.className="msg "+(ok?"ok":"err");m.textContent=text;}
  function q(name){return document.getElementsByName(name)[0].value.trim();}
  function post(url,data){
    var fd=new URLSearchParams();
    for(var k in data)fd.append(k,data[k]);
    return fetch(url,{method:"POST",body:fd}).then(function(r){return r.json();});
  }

  window.authSubmit=function(){
    var email=q("email"),pw=q("password"),code=q("code");
    if(!email){showMsg("请输入邮箱",false);return;}
    if(cur==="login"){
      if(!pw){showMsg("请输入密码",false);return;}
      post("/api/login",{email:email,password:pw}).then(function(r){
        if(r.ok){location.reload();}else{showMsg(r.error||"登录失败",false);}
      }).catch(function(){showMsg("网络错误",false);});
    }else{
      if(!code){showMsg("请先填写验证码",false);return;}
      if(pw.length<8){showMsg("密码至少 8 位",false);return;}
      post("/api/register",{email:email,code:code,password:pw}).then(function(r){
        if(r.ok){location.reload();}else{showMsg(r.error||"注册失败",false);}
      }).catch(function(){showMsg("网络错误",false);});
    }
  };

  window.sendCode=function(){
    var email=q("email");
    if(!email){showMsg("请输入邮箱",false);return;}
    if(!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)){showMsg("邮箱格式不正确",false);return;}
    post("/api/send-code",{email:email}).then(function(r){
      if(r.ok){showMsg("验证码已发送到 "+email,true);}
      else{showMsg(r.error==="SMTP_NOT_CONFIGURED"?"管理员尚未配置邮件服务":(r.error||"发送失败"),false);}
    }).catch(function(){showMsg("网络错误",false);});
  };

  window.doLogout=function(){
    post("/api/logout",{}).then(function(){location.reload();});
  };

  fetch("/api/me").then(function(r){return r.json();}).then(function(d){
    var a=document.getElementById("nav-auth"),v=document.getElementById("vip");
    if(d.user){
      var adminLink=d.is_admin?'<a href="/chat" class="btn">AI 聊天</a><a href="/admin" class="btn">管理</a>':'';
      a.innerHTML='<div class="user-chip"><span class="avatar">'+d.user[0].toUpperCase()+'</span>'+d.user+'</div>'+adminLink+'<button class="btn" onclick="doLogout()">退出</button>';
      v.classList.add("show");
      document.getElementById("vip-user").textContent=d.user;
    }else{
      a.innerHTML='<button class="btn" onclick="openAuth(\'login\')">登录</button><button class="btn btn-primary" onclick="openAuth(\'reg\')">注册</button>';
    }
  }).catch(function(){});
})();
