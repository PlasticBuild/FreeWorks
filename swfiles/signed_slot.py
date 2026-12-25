"""Restricted numeric driver reconstruction. No execution of source expressions."""
import math
import Sketcher

def install(sk,proof):
    if 'width' in proof and proof.get('verified_cap') is not True:
        raise ValueError('two-variable slot has no verified downstream profile')
    width,height,right,down=proof['dimensions']
    # Use actual endpoint positions, independent of line order and direction.
    lines=sk.Geometry
    if len(lines)!=4 or sk.ConstraintCount!=8:
        raise ValueError('unexpected rectangle topology')
    def near(x,y):
        return abs(x-y)<1e-7
    def edge(x,y,u,v):
        (i,j,k),=[(i,j,k) for i,g in enumerate(lines)
                  for a,b,j,k in [(g.StartPoint,g.EndPoint,1,2),(g.EndPoint,g.StartPoint,2,1)]
                  if near(a.x,x) and near(a.y,y) and near(b.x,u) and near(b.y,v)]
        return i,j,k
    i,start,end=edge(right-width,-down,right,-down)
    j,low,high=edge(right,-down,right,height-down)
    if sk.Document.getObject('Equations') or proof['name']!='Cx':
        raise ValueError('unresolved equation ownership')
    sheet=sk.Document.addObject('Spreadsheet::Sheet','Equations')
    sheet.set('A1','Cx')
    sheet.set('B1','=%.15g mm'%proof['value'])
    sheet.setAlias('B1','Cx')
    dual = 'width' in proof
    if dual:
        if not near(proof['width'], width) or not near(proof['value'] + width/2, right):
            raise ValueError('inconsistent slot drivers')
        sheet.set('A2', 'W')
        sheet.set('B2', '=%.15g mm' % proof['width'])
        sheet.setAlias('B2', 'SlotWidth')
        sk.addProperty("App::PropertyLinkGlobal", "FwSlotEquations", "Imported dependencies")
        sk.FwSlotEquations = sheet
        sk.setEditorMode("FwSlotEquations", 1)
    sk.Document.recompute()
    ids=sk.addConstraint([Sketcher.Constraint('DistanceX',i,start,i,end,width),
                          Sketcher.Constraint('DistanceY',j,low,j,high,height),
                          Sketcher.Constraint('DistanceX',i,end,right),
                          Sketcher.Constraint('DistanceY',i,start,-down)])
    for k,index in enumerate(ids,1):
        sk.renameConstraint(index,'D%d'%k)
    if dual:
        sk.setExpression('Constraints[%d]' % ids[0], 'Equations.SlotWidth')
        sk.setExpression('Constraints[%d]' % ids[2], 'Equations.Cx + Equations.SlotWidth / 2')
    else:
        sk.setExpression('Constraints[%d]'%ids[2],'%.15g mm + Equations.Cx'%proof['base'])
    sk.Document.recompute()
    if sk.solve()!=0 or not sk.FullyConstrained or not sk.isValid() or not all(
            near(sk.Constraints[idx].Value, wanted) for idx,wanted in
            zip(ids,(width,height,right,-down))):
        raise ValueError('signed rectangle failed validation')

