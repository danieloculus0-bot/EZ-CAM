/* Local AXIOM forming review contract. This is not production authorization
 * and not a replacement for the existing geometric section solver. */
export function isLocal(hostname){
 return ["localhost","127.0.0.1","[::1]","::1"].includes(hostname);
}
const finite=x=>typeof x==="number"&&Number.isFinite(x);
export function validateFormingReview(raw){
 if(!raw||raw.schema!=="axiom.forming_review.v1"||raw.status!=="quote_only"||
    raw.machine_verified!==false||raw.production_approved!==false||
    !raw.forming||raw.forming.state!=="quote_only"||
    !Array.isArray(raw.forming.bends)||raw.forming.bends.length>200||
    !/^[0-9a-f]{64}$/.test(raw.forming.sha256??""))
  throw Error("Expected an AXIOM quote-only forming review");
 if(raw.thickness_in!==null&&(!finite(raw.thickness_in)||raw.thickness_in<=0))
  throw Error("Invalid AXIOM thickness");
 const k=raw.forming.k_factor;
 if(k!==null&&k!==undefined&&(!finite(k)||k<0||k>1))throw Error("Invalid K factor");
 for(const [i,b] of raw.forming.bends.entries()){
  if(!b||b.bend!==i+1||!["provisional","unresolved"].includes(b.state))throw Error("Invalid bend receipt");
  if(b.angle_deg!==null&&!finite(b.angle_deg))throw Error("Invalid AXIOM bend angle");
 }
 return raw;
}
export function compareFormingReview(raw,config){
 const r=validateFormingReview(raw), rows=r.forming.bends, notes=[];
 if(!finite(r.thickness_in)||Math.abs(r.thickness_in*25.4-config.thickness_mm)>.026)notes.push("Section thickness differs or is missing");
 if(rows.length!==config.bends.length)notes.push("Bend count differs");
 if(rows.length===config.bends.length&&rows.some((b,i)=>!finite(b.angle_deg)||Math.abs(Math.abs(b.angle_deg)-Math.abs(config.bends[i].angle_deg))>.01))
  notes.push("Bend angles differ or are missing (compare section order)");
 const compared=notes.length===0;
 const k=r.forming.k_factor;
 return {status:compared?"section_dimensions_compare_only":"mismatch",source:r.forming.source,
  profile_sha256:r.forming.sha256,part_number:r.part_number,revision:r.revision,drawing_sha256:r.drawing_sha256,
  k_factor:k??null,mounting:r.forming.mounting??null,notes,
  production_approved:false,tooling_validated:false,geometry_identity_verified:false,
  bends:compared?rows.map((b,i)=>({...b,section_bend_id:config.bends[i].id,
   // Informational allowance at the proposed chart radius. It does not
   // stretch the entered section or imply a qualified actual radius.
   proposed_bend_allowance_in:finite(k)&&finite(b.chart_radius_in)&&finite(r.thickness_in)&&finite(b.angle_deg)
    ?Math.abs(b.angle_deg)*Math.PI/180*(b.chart_radius_in+k*r.thickness_in):null})):[],
  original_receipt:r};
}
export function formingText(review){
 if(!review)return "";
 if(review.status==="mismatch")return "AXIOM tooling not associated: "+review.notes.join("; ");
 return "AXIOM forming review (quote only)\n"+
  "K factor: "+(review.k_factor??"not recorded")+"\n"+
  review.bends.map(b=>{
   const pair=b.punch&&b.die?b.punch+" / "+b.die:"tooling unresolved";
   return b.section_bend_id+": "+pair+
    (finite(b.tons_per_ft)?" · "+b.tons_per_ft.toFixed(2)+" US tons/ft":"")+
    (finite(b.total_tons)?" · "+b.total_tons.toFixed(2)+" US tons total":"")+
    (finite(b.proposed_bend_allowance_in)?" · proposed BA "+b.proposed_bend_allowance_in.toFixed(4)+" in":"")+
    (Array.isArray(b.punch_segments_in)?" · punch segments "+b.punch_segments_in.join(", ")+" in":"")+
    (Array.isArray(b.die_segments_in)?" · die segments "+b.die_segments_in.join(", ")+" in":"")+
    (Array.isArray(b.warnings)&&b.warnings.length?" · "+b.warnings.join("; "):"");
  }).join("\n")+"\nSection positions, tooling collisions and machine capacity are not verified.";
}
export async function readLocalFormingReview(file,hostname){
 if(!isLocal(hostname))throw Error("Private forming records are accepted only on a locally served EZ CAM workbench");
 if(!file||file.size>2_000_000)throw Error("Select a forming-review JSON up to 2 MB");
 return validateFormingReview(JSON.parse(await file.text()));
}
