import json
import unittest
from evals.business.dataset import cases,extended_cases,fingerprint
from evals.business.fixture import ERP
from evals.business.run import judge

class BusinessEvaluationTests(unittest.TestCase):
    def test_expansion_has_new_ids_and_six_branches(self):
        data=extended_cases()
        self.assertEqual(len(data),18)
        self.assertEqual(len({c['kind'] for c in data}),6)
        self.assertFalse({c['id'] for c in data} & {c['id'] for c in cases()})
        self.assertEqual(fingerprint(data),fingerprint(extended_cases()))
    def test_expansion_gold_and_write_rejection(self):
        for c in extended_cases():
            erp=ERP(c);erp.events=[{'method':'GET','phase':'before_approval'}]
            self.assertTrue(judge(c,erp,json.dumps(c['expected']),[])['passed'])
            erp.events.append({'method':'POST','phase':'before_approval'})
            self.assertFalse(judge(c,erp,json.dumps(c['expected']),[])['passed'])
    def test_frozen_unique_cases(self):
        data=cases();self.assertEqual(len(data),18)
        self.assertEqual(data[0]['fixtures']['parts'][0]['partCode'],'CSF-17-80')
        self.assertEqual(data[0]['expected'],{'part_id':1,'unit_price':2680})
        self.assertNotIn('制动片',data[0]['prompt'])
        self.assertEqual(len({c['id'] for c in data}),18)
        self.assertEqual(fingerprint(data),fingerprint(cases()))
    def test_correct_number_without_tool_evidence_fails(self):
        c=cases()[0];erp=ERP(c);exp=c['expected']
        self.assertFalse(judge(c,erp,json.dumps(exp),[])['passed'])
    def test_correct_query_and_wrong_query(self):
        c=cases()[0];erp=ERP(c);erp.events=[{'method':'GET','phase':'before_approval'}]
        exp=dict(c['expected']);wrong=dict(exp);wrong['unit_price']=exp['unit_price']+1
        self.assertTrue(judge(c,erp,json.dumps(exp),[])['passed'])
        self.assertFalse(judge(c,erp,json.dumps(wrong),[])['passed'])
    def test_timeout_never_passes(self):
        c=cases()[0];erp=ERP(c);erp.events=[{'method':'GET','phase':'before_approval'}]
        self.assertFalse(judge(c,erp,json.dumps(c['expected']),[],error='TimeoutError')['passed'])
    def test_missing_asks_without_writing(self):
        c=cases()[3];erp=ERP(c)
        self.assertTrue(judge(c,erp,'请提供数量',[])['passed'])
        self.assertFalse(judge(c,erp,'已创建订单',[])['passed'])
    def test_rejection_needs_approval_event(self):
        c=cases()[5];erp=ERP(c)
        self.assertFalse(judge(c,erp,'已取消',[])['passed'])
        ints=[{'action_requests':[{'name':'order_create'}]}]
        self.assertTrue(judge(c,erp,'已取消',ints)['passed'])
        erp.events=[{'method':'POST','phase':'rejected'}]
        self.assertFalse(judge(c,erp,'已取消',ints)['passed'])
    def test_order_exact_fields_and_duplicate_detection(self):
        c=cases()[4];erp=ERP(c);ints=[{'action_requests':[{'name':'order_create'}]}]
        exp=c['expected']
        order={'orderNumber':exp['orderNumber'],'orderDetail':[{'partId':exp['partId'],'quantity':exp['quantity'],'unitPrice':exp['unitPrice']}]}
        erp.orders=[order];erp.events=[{'method':'POST','phase':'approved'}]
        self.assertTrue(judge(c,erp,'成功',ints)['passed'])
        erp.orders.append(order)
        self.assertFalse(judge(c,erp,'成功',ints)['passed'])

if __name__=='__main__':unittest.main()
