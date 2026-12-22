import test from "node:test";
import assert from "node:assert/strict";
import {compareFormingReview,formingText,isLocal,readLocalFormingReview} from "./forming-review.mjs";
import {buildBrakeOperation,DEFAULT_BRAKE_SECTION} from "./brake-workflow.mjs";

const receipt={schema:"axiom.forming_review.v1",status:"quote_only",machine_verified:false,production_approved:false,
 thickness_in:2/25.4,part_number:"SYNTHETIC",forming:{state:"quote_only",source:"Synthetic tooling",sha256:"a".repeat(64),
 k_factor:.37,bends:[1,2].map(bend=>({bend,state:"provisional",angle_deg:90,punch:"P-test",die:"D-test",
 chart_radius_in:.12,tons_per_ft:4,total_tons:3,punch_segments_in:[5],die_segments_in:[5],warnings:[]}))}};
test("receipt data attaches to same simulated section only when dimensions compare",()=>{
 const r=compareFormingReview(receipt,DEFAULT_BRAKE_SECTION);
 assert.equal(r.status,"section_dimensions_compare_only");assert.equal(r.bends.length,2);
 assert.equal(r.bends[0].section_bend_id,"B1");
 assert.ok(r.bends[0].proposed_bend_allowance_in>0);
 assert.equal(r.tooling_validated,false);
 assert.match(formingText(r),/P-test \/ D-test/);
 const mismatch=compareFormingReview(receipt,{...DEFAULT_BRAKE_SECTION,thickness_mm:3});
 assert.equal(mismatch.status,"mismatch");assert.equal(mismatch.bends.length,0);
});
test("browser rejects private files on public site",async()=>{
 assert.equal(isLocal("127.0.0.1"),true);
 assert.equal(isLocal("example.org"),false);
 const file={size:100,text:async()=>JSON.stringify(receipt)};
 await assert.rejects(readLocalFormingReview(file,"example.org"),/locally served/);
 assert.equal((await readLocalFormingReview(file,"localhost")).part_number,"SYNTHETIC");
});
test("quote export includes the receipt without giving it an approved status",()=>{
 const result=buildBrakeOperation("bystronic",DEFAULT_BRAKE_SECTION,{quantity:2,machine_rate_per_hour:60,
 setup_minutes:15,overhead_percent:10,margin_percent:20,seconds_per_bend:8,handling_seconds:3},{forming_receipt:receipt});
 assert.equal(result.estimate.brake_review.forming_review.bends.length,2);
 assert.equal(result.estimate.brake_review.production_approved,false);
});
