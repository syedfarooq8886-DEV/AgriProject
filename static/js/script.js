document.addEventListener("DOMContentLoaded",function(){
  var csrf=document.querySelector('meta[name="csrf-token"]');
  var csrfHeaders=csrf?{"X-CSRFToken":csrf.content}:{};
  function loadForecast(cropId,target){
    if(!target||!cropId)return;
    target.textContent="7/15/30-day forecast estimates loading…";
    fetch("/api/forecast/"+encodeURIComponent(cropId)+"/0",{headers:csrfHeaders})
      .then(function(r){return r.json()})
      .then(function(data){
        if(data.error){target.textContent=data.error;return}
        var periods=data.forecasts||{}, parts=[];
        [7,15,30].forEach(function(days){
          var result=periods[String(days)];
          if(!result||result.error){parts.push(days+" days: not enough data");return}
          var label=result.is_sample?"SAMPLE estimate":"estimate";
          if(result.estimate_source==="baseline"){label=result.baseline_name+" baseline estimate (model does not beat simple baseline)"}
          parts.push(days+" days "+label+" ₹"+result.predicted_price.toFixed(2)+"/kg (model MAE ₹"+result.mae.toFixed(2)+")");
          if(result.change>result.mae){
            parts.push("Suggested selling period: "+days+" days (expected gain exceeds model MAE)");
          }
        });

        target.textContent=parts.join(" · ")+" — forecasts are not guarantees.";
      })
      .catch(function(){target.textContent="Forecast service unavailable; no price guess is shown."});
  }
  document.querySelectorAll(".forecast-display").forEach(function(target){loadForecast(target.dataset.crop,target)});
  document.querySelectorAll("[data-price-suggest]").forEach(function(form){
    var crop=form.querySelector("[name=crop_id]"),price=form.querySelector("[name=price]");
    if(!crop)return;
    var latest=null;
    function checkPrice(){
      var warning=document.querySelector("#price-warning");
      if(!warning||!latest||!price)return;
      var p=Number(price.value),messages=[];
      if(latest.msp!==null&&p>0&&p<latest.msp)messages.push("Warning: your price is below the published MSP guide.");
      if(latest.minimum!==null&&p>0&&(p<latest.minimum||p>latest.maximum))messages.push("Price is outside the fair guide; include an exceptional-price reason for admin review.");
      warning.textContent=messages.join(" ");
    }
    function update(){
      var option=crop.options[crop.selectedIndex],target=document.querySelector("#price-suggestion");
      if(!target)return;
      fetch("/pricing/suggest?crop="+encodeURIComponent(option.text),{headers:{"X-CSRFToken":document.querySelector('meta[name=\"csrf-token\"]').content}})
        .then(function(r){return r.json()})
        .then(function(d){
          latest=d;
          target.textContent=d.reference===null?"No verified market price available; do not treat a forecast as a quote.":"Verified reference ₹"+d.reference.toFixed(2)+"/kg. Fair guide ₹"+d.minimum.toFixed(2)+"–₹"+d.maximum.toFixed(2)+"/kg. "+d.message;
          if(d.msp!==null)target.textContent+=" MSP guide ₹"+d.msp.toFixed(2)+"/kg.";
          checkPrice();
        })
        .catch(function(){target.textContent="Price guide unavailable; enter your own price."});
      loadForecast(crop.value,document.querySelector("#forecast-suggestion"));
    }
    crop.addEventListener("change",update);
    if(price)price.addEventListener("input",checkPrice);
    update();
  });
  document.querySelectorAll("img[data-fallback]").forEach(function(img){
    img.addEventListener("error",function(){if(!img.dataset.failed){img.dataset.failed="1";img.src=img.dataset.fallback}});
  });
    var canvas=document.getElementById("market-price-chart");
    if(canvas&&window.Chart){
      fetch("/api/price-history/"+canvas.dataset.crop,{headers:csrfHeaders}).then(function(r){return r.json()}).then(function(rows){
        rows=rows.filter(function(row){return !row.sample});
        new Chart(canvas,{type:"line",data:{labels:rows.map(function(x){return x.date}),datasets:[{label:"Verified ₹/kg",data:rows.map(function(x){return x.price}),borderColor:"#39834b",backgroundColor:"rgba(57,131,75,.12)",fill:true,tension:.25}]},options:{responsive:true,plugins:{legend:{display:true}},scales:{y:{beginAtZero:false}}}});
      }).catch(function(){var message=document.createElement("p");message.textContent="Verified market chart unavailable.";canvas.parentNode.appendChild(message)});
    }
});
