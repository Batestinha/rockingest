import assert from "node:assert/strict";
import test from "node:test";
import { pageEvidenceSha256, proposedOutputSha256 } from "./sourcePageReview.js";

test("approval fingerprint survives an identical cycle but changes with the URL page or evidence",()=>{
  const page={pageNumber:3,pageKey:"approach",sourceUrl:"https://example.test/approach",
    text:"Access via the ridge",artifact:{regions:[1]},extractionVersion:"parser-v1"};
  assert.equal(pageEvidenceSha256(page),pageEvidenceSha256({...page}));
  assert.notEqual(pageEvidenceSha256(page),pageEvidenceSha256({...page,sourceUrl:"https://example.test/other"}));
  assert.notEqual(pageEvidenceSha256(page),pageEvidenceSha256({...page,text:"Access via the road"}));
});

test("a proposal status change preserves review but a changed fact invalidates it",()=>{
  const fact={id:"one",payload:{name:"Ridge"},proposalStatus:"pending"};
  assert.equal(proposedOutputSha256([fact]),proposedOutputSha256([{...fact,proposalStatus:"approved"}]));
  assert.notEqual(proposedOutputSha256([fact]),proposedOutputSha256([{...fact,payload:{name:"Road"}}]));
});
