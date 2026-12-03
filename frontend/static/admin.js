(function(){
  function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c];});}
  function fmt(ts){if(!ts)return "-";var d=new Date(ts*1000);return d.toLocaleString("zh-CN",{hour12:false});}
  function uaShort(ua){if(!ua)return "-";var m=String(ua).match(/(Chrome|Firefox|Safari|Edge|iPhone|Android|curl|Mozilla)[^\s]*/i);return esc(m?m[0]:String(ua).slice(0,40));}
  function mgrMsg(text,ok){var el=document.getElementById("mgr-msg");if(el){el.style.color=ok?"#86efac":"#fca5a5";el.textContent=text||"";}}

  fetch("/api/admin/data").then(function(r){if(r.status===401)throw new Error("auth");if(r.status===403)throw new Error("forbidden");return r.json();}).then(function(d){
    document.getElementById("user-count").textContent=d.users.length;
    document.getElementById("visit-count").textContent=d.visits.length;
    document.getElementById("user-rows").innerHTML=d.users.length?d.users.map(function(u){
      return "<tr><td>"+u.id+"</td><td>"+esc(u.email)+"</td><td class='muted'>"+fmt(u.created_at)+"</td></tr>";
    }).join(""):"<tr><td colspan='3' class='muted'>暂无用户</td></tr>";
    document.getElementById("visit-rows").innerHTML=d.visits.length?d.visits.map(function(v){
      return "<tr><td class='muted'>"+fmt(v.ts)+"</td><td>"+esc(v.identity||"匿名访客")+"</td><td>"+esc(v.ip)+"</td><td>"+esc(v.path)+"</td><td>"+esc(v.method)+"</td><td class='muted'>"+uaShort(v.ua)+"</td></tr>";
    }).join(""):"<tr><td colspan='6' class='muted'>暂无访问记录，页面刷新后即可开始记录</td></tr>";
  }).catch(function(e){
    var w=document.querySelector(".admin-wrap");
    var denied=(e&&e.message)==="forbidden";
    var title=denied?"无权限访问":"请先登录";
    var link=denied?"<a href='/'>返回首页</a>":"<a href='/'>返回首页登录</a>";
    if(w)w.innerHTML="<div style='padding:80px 0;text-align:center'><h1>"+title+"</h1><p class='muted' style='margin:16px 0'>"+link+"</p></div>";
  });

  // 仅主管理员显示"管理员管理"面板
  var currentLogFile="access.log";
  window.currentLogFile="access.log";
  window.loadLog=function(file,btn){
    currentLogFile=file;window.currentLogFile=file;
    if(btn){document.querySelectorAll(".log-tabs .btn[data-log]").forEach(function(b){b.classList.remove("active");});btn.classList.add("active");}
    document.getElementById("log-file-label").textContent=file;
    var view=document.getElementById("log-view");
    view.textContent="加载中…";
    fetch("/api/admin/logs?file="+encodeURIComponent(file)+"&n=200")
      .then(function(r){return r.json();}).then(function(d){
        if(!d||!d.ok){view.textContent="加载失败";return;}
        view.textContent=d.lines.length?d.lines.join("\n"):"（暂无日志）";
        view.scrollTop=view.scrollHeight;
      }).catch(function(){view.textContent="网络错误";});
  };

  fetch("/api/me").then(function(r){return r.json();}).then(function(me){
    if(!me||!me.is_owner)return;
    var panel=document.getElementById("mgr-panel");
    if(panel)panel.style.display="";
    var logPanel=document.getElementById("log-panel");
    if(logPanel){logPanel.style.display="";loadLog("access.log",null);}
    return fetch("/api/admin/managers").then(function(r){return r.json();}).then(function(d){
      if(!d||!d.ok)return;
      renderManagers(d.owner,d.admins);
    });
  }).catch(function(){});

  function renderManagers(owner,admins){
    var list=(admins||[]).slice();
    if(owner&&list.indexOf(owner)<0)list.unshift(owner);
    document.getElementById("mgr-count").textContent=list.length;
    document.getElementById("mgr-rows").innerHTML=list.map(function(email){
      var isOwner=(email===owner);
      var role=isOwner?"<span class='role-owner'>主管理员</span>":"<span class='role-admin'>管理员</span>";
      var act=isOwner?"<span class='muted'>—</span>":"<button class='btn btn-danger' onclick=\"removeManager('"+esc(email)+"')\">移除</button>";
      return "<tr><td>"+esc(email)+"</td><td>"+role+"</td><td>"+act+"</td></tr>";
    }).join("");
  }

  function reloadManagers(){
    return fetch("/api/admin/managers").then(function(r){return r.json();}).then(function(d){
      if(d&&d.ok)renderManagers(d.owner,d.admins);
    });
  }

  window.addManager=function(){
    var el=document.getElementById("mgr-email");
    var email=(el.value||"").trim().toLowerCase();
    if(!email){mgrMsg("请输入邮箱",false);return;}
    mgrMsg("处理中…",true);
    fetch("/api/admin/managers/add",{method:"POST",body:new URLSearchParams({email:email})})
      .then(function(r){return r.json().then(function(d){return {ok:r.ok,d:d};});})
      .then(function(x){
        if(x.ok&&x.d.ok){el.value="";mgrMsg("已添加 "+email,true);return reloadManagers();}
        mgrMsg(x.d.error||"添加失败",false);
      }).catch(function(){mgrMsg("网络错误",false);});
  };

  window.removeManager=function(email){
    if(!confirm("确认移除管理员 "+email+" ？"))return;
    mgrMsg("处理中…",true);
    fetch("/api/admin/managers/remove",{method:"POST",body:new URLSearchParams({email:email})})
      .then(function(r){return r.json().then(function(d){return {ok:r.ok,d:d};});})
      .then(function(x){
        if(x.ok&&x.d.ok){mgrMsg("已移除 "+email,true);return reloadManagers();}
        mgrMsg(x.d.error||"移除失败",false);
      }).catch(function(){mgrMsg("网络错误",false);});
  };

  window.doLogout=function(){
    fetch("/api/logout",{method:"POST",body:new URLSearchParams()}).then(function(){location.href="/";});
  };
})();
