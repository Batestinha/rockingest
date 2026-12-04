import {readFileSync} from 'node:fs';
import {z} from 'zod';
import {RecordFieldsSchema} from '@batestinha/rockexplorer/climbing/model';
import {normalizeGrade} from '@batestinha/rockexplorer/climbing/grade-normalize';

const grades=z.array(RecordFieldsSchema.shape.grade).max(256).parse(JSON.parse(readFileSync(0,'utf8')));
process.stdout.write(JSON.stringify(grades.map(grade=>normalizeGrade(grade))));
